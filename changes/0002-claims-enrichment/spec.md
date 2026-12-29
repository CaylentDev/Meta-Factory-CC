---
schema_version: "1.0"
id: "0002-claims-enrichment"
title: Claims enrichment ELT
status: approved
profile: batch-elt
owners:
  product_owner: Michael
  policy_owners: {data: Michael, security: Michael, cost: Michael}
  release_manager: Michael
data_classification: internal
risk_tier: standard
staging_data: synthetic
allowed_paths:
  - pipelines/claims_enrichment/**
  - tests/unit/**
protected_paths:
  - evals/**
  - contracts/**
  - changes/**
  - REVIEW.md
  - bands.yaml
  - factory-manifest.yaml
  - CLAUDE.md
  - AGENTS.md
  - .claude/**
  - .devcontainer/**
  - .copier-answers.yml
  - .factory-lock.yaml
  - .github/**
  - policy/**
  - gates/**
  - infra/**
  - verify.sh
  - VERIFICATION.md
inputs:
  - {name: raw.claims, classification: internal, contract: contracts/raw_claims.yaml}
  - {name: raw.providers, classification: internal, contract: contracts/raw_providers.yaml}
  - {name: raw.diagnosis_codes, classification: public, contract: contracts/raw_diagnosis_codes.yaml}
outputs:
  - name: marts.claims_enriched
    classification: internal
    contract: contracts/claims_enriched.yaml
    grain: [claim_id]
    partition_by: day(service_date)
    forbidden_fields: [member_name, ssn, date_of_birth, member_id]
  - name: marts.claims_quarantine
    classification: internal
    contract: contracts/claims_quarantine.yaml
    grain: [row_key]
    partition_by: day(service_date)
    forbidden_fields: [member_name, ssn, date_of_birth, member_id]
evals:
  - {id: provider_match_rate, metric: matched_claims / valid_claims, op: ">=", threshold: 0.98}
  - {id: row_reconciliation, metric: abs(valid_in - rows_out), op: "==", threshold: 0}
  - {id: pii_leaks, metric: forbidden_values_found, op: "==", threshold: 0}
slos:
  freshness_minutes: 60
  staging_run_minutes: 15
  success_rate: 0.99
limits:
  fix_attempts: 3
  model_budget_usd: 25
acceptance_criteria:
  - {id: AC-01, text: "Every valid claim appears exactly once in marts.claims_enriched, keyed by claim_id"}
  - {id: AC-02, text: "Invalid claims go to marts.claims_quarantine with a reason and never reach the mart"}
  - {id: AC-03, text: "Provider specialty comes from raw.providers; a claim with no match keeps a null specialty and is counted"}
  - {id: AC-04, text: "claim_age_days is the number of days from service_date to submitted_date and is never negative"}
  - {id: AC-05, text: "is_high_cost is true exactly when billed_amount is at least 10000.00"}
  - {id: AC-06, text: "member_key is a keyed hash of member_id, and no raw identifier or free-text name reaches an output or a log"}
  - {id: AC-07, text: "Running a partition again, or backfilling it, gives the same rows and no duplicates"}
  - {id: AC-08, text: "A late or corrected claim replaces its earlier version by the latest submitted_date"}
---

# Spec: claims enrichment ELT

Status: **draft**. Approving this file is gate G0 and starts the live run (plan task T12), so it waits until then.

## What it does

Reads synthetic claims, providers and diagnosis codes from Iceberg `raw` tables. It validates and joins them by daily
partition and publishes one clean table and one quarantine table.

## Input columns

| Dataset | Columns |
| --- | --- |
| `raw.claims` | `claim_id`, `member_id`, `member_name`, `ssn`, `date_of_birth`, `provider_id`, `diagnosis_code`, `service_date`, `submitted_date`, `billed_amount` |
| `raw.providers` | `provider_id`, `provider_name`, `specialty`, `state` |
| `raw.diagnosis_codes` | `diagnosis_code`, `description`, `category` |

## Output columns

| Dataset | Columns |
| --- | --- |
| `marts.claims_enriched` | `claim_id`, `member_key`, `provider_id`, `provider_specialty`, `provider_state`, `diagnosis_code`, `diagnosis_category`, `service_date`, `submitted_date`, `billed_amount`, `claim_age_days`, `is_high_cost` |
| `marts.claims_quarantine` | `row_key`, `claim_id`, `service_date`, `reason` |

## A claim is invalid when

`claim_id` or `service_date` is missing; `billed_amount` is missing or not above zero; `submitted_date` is before
`service_date`; or `diagnosis_code` is not in the reference table. An unknown provider is not invalid (AC-03).

`row_key` is a keyed hash of the raw row, because an invalid row may have no `claim_id`.

A row with no `service_date` is quarantined under its `submitted_date` partition.

## Out of scope

Real claims, payment rules, fraud scoring, and any model training.
