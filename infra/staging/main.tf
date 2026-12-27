# Staging and a stand-in for production, on whatever cluster the kubeconfig names. gates/staging.py applies it.

terraform {
  required_version = "~> 1.13"
  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "3.6.0"
    }
  }
}

variable "kubeconfig" { type = string }
variable "context" { type = string }
variable "pipeline" { type = string }

# Where the stack goes. Both namespaces always exist: staging needs a production that it must not reach.
variable "namespace" {
  type    = string
  default = "staging"
  validation {
    condition     = contains(["staging", "prod-sim"], var.namespace)
    error_message = "The stack goes to staging or to prod-sim."
  }
}

# Production starts with none. gates/production.py starts the pipeline once its shadow run has passed.
variable "dagster_replicas" {
  type    = number
  default = 1
}

variable "pipeline_image" {
  type = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.pipeline_image))
    error_message = "Deploy by digest, not by tag."
  }
}

variable "lakekeeper_image" {
  type = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.lakekeeper_image))
    error_message = "Deploy by digest, not by tag."
  }
}

# Made up for each cluster by gates/staging.py. The state file holds them too, and is deleted with the cluster.
variable "secrets" {
  type      = object({ pg_password = string, s3_key_id = string, s3_key_secret = string, hash_key = string })
  sensitive = true
}

provider "kubernetes" {
  config_path    = var.kubeconfig
  config_context = var.context
}

locals {
  values = {
    namespace        = var.namespace
    warehouse        = var.namespace == "staging" ? "staging" : "production"
    dagster_replicas = var.dagster_replicas
    pipeline         = var.pipeline
    pipeline_image   = var.pipeline_image
    lakekeeper_image = var.lakekeeper_image
    s3_image         = "chrislusf/seaweedfs:4.59@sha256:99e4fa17c0e5e449e75faa67957a6216b4c342f9c5ab868474c25d5f028c3aef"
    collector_image  = "otel/opentelemetry-collector-contrib:0.160.0@sha256:799dc6cf12c96192af37b5bdba804da8c10b3bc563b43cb90c3f3c58d9572ad6"
  }
  documents = flatten([for f in ["stack", "prod-sim"] :
  [for d in split("\n---\n", templatefile("${path.module}/manifests/${f}.yaml.tftpl", local.values)) : yamldecode(d)]])
  # Network rules go first, so no pod ever starts without them.
  rules     = { for d in local.documents : d.metadata.name => d if d.kind == "NetworkPolicy" }
  workloads = { for d in local.documents : "${d.metadata.namespace}/${d.kind}/${d.metadata.name}" => d if d.kind != "NetworkPolicy" }
  pg        = "postgresql://postgres:${var.secrets.pg_password}@postgres:5432"
}

resource "kubernetes_namespace_v1" "this" {
  for_each = toset(["staging", "prod-sim"])
  metadata {
    name   = each.key
    labels = { "pod-security.kubernetes.io/enforce" = "baseline" }
  }
}

resource "kubernetes_secret_v1" "store" {
  metadata {
    name      = "store"
    namespace = kubernetes_namespace_v1.this[var.namespace].metadata[0].name
  }
  data = {
    pg_password = var.secrets.pg_password
    "s3.json" = jsonencode({ identities = [{
      name        = "stack"
      credentials = [{ accessKey = var.secrets.s3_key_id, secretKey = var.secrets.s3_key_secret }]
      actions     = ["Admin", "Read", "Write", "List", "Tagging"]
    }] })
  }
}

resource "kubernetes_secret_v1" "lakekeeper" {
  metadata {
    name      = "lakekeeper"
    namespace = kubernetes_namespace_v1.this[var.namespace].metadata[0].name
  }
  data = {
    LAKEKEEPER__PG_DATABASE_URL_READ  = "${local.pg}/lakekeeper"
    LAKEKEEPER__PG_DATABASE_URL_WRITE = "${local.pg}/lakekeeper"
    LAKEKEEPER__PG_ENCRYPTION_KEY     = var.secrets.hash_key
    LAKEKEEPER__BASE_URI              = "http://lakekeeper:8181"
  }
}

resource "kubernetes_secret_v1" "pipeline" {
  metadata {
    name      = "pipeline"
    namespace = kubernetes_namespace_v1.this[var.namespace].metadata[0].name
  }
  data = {
    DAGSTER_PG_URL   = "${local.pg}/dagster"
    S3_KEY_ID        = var.secrets.s3_key_id
    S3_KEY_SECRET    = var.secrets.s3_key_secret
    FACTORY_HASH_KEY = var.secrets.hash_key
  }
}

resource "kubernetes_manifest" "rules" {
  for_each   = local.rules
  manifest   = each.value
  depends_on = [kubernetes_namespace_v1.this]
}

resource "kubernetes_manifest" "workloads" {
  for_each   = local.workloads
  manifest   = each.value
  depends_on = [kubernetes_manifest.rules, kubernetes_secret_v1.store, kubernetes_secret_v1.lakekeeper, kubernetes_secret_v1.pipeline]
}
