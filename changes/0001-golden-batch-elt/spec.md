---
schema_version: "1.0"
id: "0001-golden-batch-elt"
title: Golden child factory for batch ELT pipelines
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
    forbidden_fields: [member_name, ssn, date_of_birth, member_id_raw]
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
  - {id: AC-01, text: "The validator accepts the sample spec and rejects every malformed fixture"}
  - {id: AC-02, text: "OPA rejects any input or output classified above the manifest, and any missing or unknown class"}
  - {id: AC-03, text: "The Build agent cannot write evals, contracts or protected paths by file tool, shell, symlink, rename or git"}
  - {id: AC-04, text: "A lock hook that crashes, times out or is missing blocks the write"}
  - {id: AC-05, text: "The patch applier rejects out-of-scope paths, renames, symlinks, submodules and mode changes"}
  - {id: AC-06, text: "The Test Author workspace contains no implementation file"}
  - {id: AC-07, text: "The locked tests fail before the build and pass after it"}
  - {id: AC-08, text: "G1 rejects a plan with an unmapped criterion or an out-of-scope path"}
  - {id: AC-09, text: "G1b uses the reviewer agent for standard tier and stops for a person on elevated and regulated"}
  - {id: AC-10, text: "Rerun, backfill and late data give the same correct rows with no duplicates"}
  - {id: AC-11, text: "G4 raises an under-rated finding to its rubric minimum, and malformed review output blocks"}
  - {id: AC-12, text: "Staging runs the exact commit SHA and image digest that passed G4"}
  - {id: AC-13, text: "Staging pods cannot reach the production data store"}
  - {id: AC-14, text: "Merge to main is refused for every bot and without a code-owner approval"}
  - {id: AC-15, text: "Production waits for the named release manager; shadow run and Iceberg rollback work"}
  - {id: AC-16, text: "Bands stay quiet on weekends and holidays, and a real breach drafts one new intent.md"}
  - {id: AC-17, text: "Fixtures are synthetic and repeatable from a seed; no identifier reaches outputs or logs"}
  - {id: AC-18, text: "verify.sh emits schema-valid JSON and never counts a skipped check as a pass"}
  - {id: AC-19, text: "The sample pipeline goes from approved spec to staging with zero human steps"}
  - {id: AC-20, text: "Each GitHub App holds only its listed permissions, and no static GitHub token exists"}
---

# Spec: golden `batch-elt` child factory

The block above is the canonical spec data. `spec.yaml` is an extracted copy, and the validator fails if they differ.
Agents act on the block; people approve the whole file.

This spec does two jobs in Phase 0. It is the contract for hand-building the factory, and its dataset fields are the
contract for the first pipeline the factory builds. That pipeline gets its own spec,
`changes/0002-claims-enrichment/spec.md`, with the same dataset fields. You approve that one too, because it is the G0
that starts the live run.

## 1. Terms

| Term | Meaning here |
| --- | --- |
| Factory run | One workflow run, started by an approved spec landing on `main`, ending in staging or a halt |
| Locked paths | `evals/` and `contracts/`: written once by the Test Author, then read-only for Build and Fix |
| Protected paths | Everything in `protected_paths`: the Build agent can never change them |
| Halt | The run stops, labels the PR `needs-human` and records why. It never loosens a gate to continue |

## 2. Repository layout

`Meta-Factory-CC` holds the golden factory **at its root** in Phase 0, because GitHub only honors workflows,
CODEOWNERS and rulesets at the root. In Phase 1 the L2 code is added beside it, and the root becomes the reference
that the rendered blueprint is compared with.

```
factory-manifest.yaml      domain, profile, data_classification, risk_tier, staging_data
changes/<id>/              intent.md, spec.md, spec.yaml, plan.md, incident records
evals/  contracts/         acceptance tests, thresholds, data contracts (locked)
pipelines/<name>/          dbt project, Dagster definitions, Dockerfile (what the Build agent writes)
gates/                     g0 to g5, patch applier, lock check, spec validator, model gateway
policy/                    Rego rules and their tests
schemas/                   JSON Schemas: manifest, spec, plan, review, report, release record
fixtures/                  seeded synthetic generator, business calendar
infra/                     OpenTofu modules and Kubernetes manifests
.claude/agents/            test-author, builder, plan-reviewer, code-reviewer
REVIEW.md  REVIEW.local.md bands.yaml  verify.sh  VERIFICATION.md
```

`.copier-answers.yml` and `.factory-lock.yaml` exist as protected placeholders until Phase 1 fills them.

## 3. The run, stage by stage

All of it is one workflow, `factory-run.yml`, started by a push to `main` that adds an approved spec. Running from
`main` matters for two reasons: a PR branch cannot alter the gate code that judges it, and GitHub's keyless App
tokens are bound to one workflow file on one branch.

| Step | Who | What must be true to continue |
| --- | --- | --- |
| **G0** spec approved | Person | Schema valid; OPA passes; the spec PR has a code-owner approval; every flagged concern names a policy owner who approved |
| Write tests | Test Author agent | Sees only the spec, contracts, and org skills. Output touches only `evals/` and `contracts/` |
| Lock | Deterministic | Records the git tree hashes of both folders. Tests must fail at this point (AC-07) |
| Write plan | Builder agent | Produces `plan.md` with a machine-readable block |
| **G1** plan scope | Deterministic | Paths are inside `allowed_paths`, none protected, every criterion mapped to a test that exists |
| **G1b** plan review | Reviewer agent (`standard`), person (`elevated`, `regulated`) | Idempotency, partitioning, backfill and failure modes each answered; no blocker |
| Build | Builder agent | Patch passes the applier |
| **G2** build and tests | Deterministic | Image builds from digest-pinned bases; unit, integration, contract and data-quality tests pass |
| **G3** evals | Deterministic | Every threshold in the spec met; lock hashes unchanged |
| **G4** review | Static and policy checks, then Reviewer agent | No blocker after minimum severities are applied |
| Staging deploy | Deployer App | Deploys the PR branch commit by SHA and digest. `main` is not touched |
| **G5** acceptance | Deterministic | Smoke run, lineage events, SLOs and evals pass in staging; release record written |
| **Merge** | Person (code owner) | GitHub ruleset |
| **Production** | Person (release manager) | GitHub environment approval, then shadow run, then promote |

**Fix loop.** A failure in G2, G3, G4 or G5 returns to the Builder with the failure report, at most three times and
within the model budget. After that the run halts. A plan that G1 or G1b refuses goes back the same way, with its own count.

**When a locked test is wrong.** The Builder cannot fix it and neither can the run. It halts, and a person amends the
spec, which starts a new version. This is slower than letting an agent arbitrate, and it keeps the lock absolute.

**Release record.** It is stored as a workflow artifact and a GitHub deployment payload keyed by commit SHA. Committing
it to the branch would change the SHA that was just verified.

## 4. Classification and policy

Order: `public < internal < confidential < regulated`. OPA rules, all of which deny when a value is missing:

1. No input or output may exceed the manifest's `data_classification`.
2. An output may not be classified below its highest input unless a policy owner approved a named declassification.
3. `regulated` requires `staging_data: synthetic`. `masked` needs a policy-owner exception and a ZDR endpoint.
4. The spec's `risk_tier` may not be lower than the manifest's.
5. Above `internal`, the model endpoint must be marked ZDR. Otherwise the run does not start.

**The sample is `internal` and `standard`, on purpose.** Its claims are invented, so `internal` is accurate. Real
claims would be `regulated`, which requires a human plan review at G1b, and EX1 requires zero human steps after
approval. So this factory must refuse real claims, and AC-02 tests that it does.

## 5. How the lock holds

A Claude Code hook alone is not enough. Hooks fail open by default when they crash or time out, and a hook on the
edit tools does not see a write made by a shell command. So there are four layers, each tested separately:

| Layer | Stops | Tested by |
| --- | --- | --- |
| 1. Managed `PreToolUse` hook with `onFailure: block`, plus deny rules, in root-owned managed settings | Edit and Write tools; tampering with project settings | AC-03, AC-04 |
| 2. The agent runs as an unprivileged user; locked and protected paths are mounted read-only; the shell sandbox is mandatory | Shell, scripts, symlinks, subprocesses | AC-03 |
| 3. The agent has no GitHub token. It outputs a patch, and a separate job checks and applies it | Everything that got past 1 and 2 | AC-05 |
| 4. Lock hashes are checked again at G2, G3, G4 and G5 | Any later change, by anyone | AC-03 |

Layer 3 is the boundary we rely on. Layers 1 and 2 give the agent a fast, clear refusal.

## 6. Identities

| App | Repository permissions | Used for |
| --- | --- | --- |
| `factory-test-author[bot]` | contents: write, pull requests: write | Pushes `evals/` and `contracts/` |
| `factory-builder[bot]` | contents: write, pull requests: write | Opens spec and build PRs; pushes checked patches |
| `factory-deployer[bot]` | contents: read, deployments: write | Staging deploy and release record |
| `factory-reviewer[bot]` | contents: read, pull requests: read | Plan Reviewer and Code Reviewer, in separate sessions |

- None has `workflows`, `administration` or `checks: write`. None is on a ruleset bypass list or in CODEOWNERS.
- We use a deployer and no merger, because staging deploys straight from the verified branch.
- The reviewer App is truly read-only, so it cannot post. A deterministic step validates its JSON, applies minimum
  severities and publishes the result. This also stops a reviewer agent from publishing a softened verdict.
- Tokens come from GitHub's keyless App federation. It is in **public preview** and needs an App owned by an
  organization. The fallback is an App private key held as an environment secret, recorded as a deviation if used.

## 7. Model gateway and leak controls

- Agents reach the model only through a gateway process owned by another user on the runner. It holds the credential,
  enforces a model allowlist and the budget, redacts identifiers in both directions, and logs metadata only.
- All other agent network access is blocked. Dependencies are installed before the agent starts.
- Tool output and job logs pass through the same redactor.
- Specs, fixtures and repository text are treated as untrusted input. An injected instruction meets an agent with no
  token, no network and a patch check behind it.
- **ZDR is not claimed for Phase 0.** It needs separate enablement by Anthropic. Until an endpoint is marked ZDR, rule
  5 in section 4 keeps every run at `internal` or below.

## 8. L0 software: the claims enrichment pipeline

Synthetic claims, providers and diagnosis codes land in Iceberg `raw` tables. dbt validates and joins them, derives
`claim_age_days`, `is_high_cost` and `provider_specialty`, replaces the member ID with a keyed hash, and quarantines
invalid rows with a reason. Dagster runs it by daily partition.

| Concern | Choice | Reason |
| --- | --- | --- |
| Transform | dbt-core 1.12 with dbt-duckdb 1.12 and DuckDB 2.0 | One process, no warehouse. DuckDB writes Iceberg through a REST catalog |
| Orchestration | Dagster 1.13 on Kubernetes | Partitions and backfills are built in |
| Tables | Iceberg, Lakekeeper REST catalog, SeaweedFS object store | Both sit behind standard interfaces (Iceberg REST, S3), so either can be swapped |
| Rollback and time travel | PyIceberg 0.12 | DuckDB's write documentation does not cover snapshot rollback |
| Telemetry | OpenLineage and OpenTelemetry to in-cluster collectors | Assertable at G5 |
| Infrastructure | OpenTofu 1.13, Kubernetes manifests | Same modules for any cluster, selected by variables |

Known limit: dbt-duckdb treats Iceberg catalogs as non-transactional. Each model therefore commits with a single
`MERGE`, and consumers read the mart only after its audit passes. We do not claim atomic commits across tables.

**Staging** is a fresh Kubernetes cluster (kind) created inside the workflow, with separate `staging` and `prod-sim`
namespaces. It proves the deploy, network policy, lineage and SLO checks at no cost. It disappears after the run, so
evidence is archived. The same modules accept a kubeconfig for a lasting cluster later.

**Production** is the `prod-sim` namespace. It exercises the approval, shadow run, promotion and rollback, and is not
a real production system.

## 9. The human gates

GitHub must be able to tell a person from an agent. Today it cannot: `BreakthruDevelopment` is a personal account, and
the agents act through that same login. An agent using it could approve as you. Three things fix this for Phase 0:

1. The repository lives in a **GitHub organization**. Organization-owned Apps, keyless tokens and organization
   rulesets need one.
2. Factory PRs, including spec PRs, are opened by the bots, so you can approve them. GitHub does not let an author
   approve their own PR. The patch applier has a separate spec mode that may write only `changes/<id>/`.
3. Once the build is finished, the Claude GitHub App is removed from the repository, and no agent runner is pointed at
   it. EX4 is only claimed after that.

The remaining gap: any tool signed in on your own computer as you can still act as you. Adding the
Claude GitHub App back for Phase 1 work would also reopen the gap. A login that no agent ever uses closes both, and is
required before any `elevated` or `regulated` factory.

**Ruleset on `main`:** PR required, one code-owner approval, stale approvals dismissed, last push approved by someone
else, gate checks required, no bypass. **`production` environment:** you as required reviewer, administrator bypass
off. Self-review stays allowed for `standard` tier, since you both merge and release. It must be off, with two
different people, for higher tiers.

The repository must be **public** for this, unless it is on GitHub Enterprise: required reviewers on environments are
not available to private repositories on the Free, Pro or Team plans.

## 10. Review rubric

`REVIEW.md` lists finding types, each with an ID and a minimum severity (`blocker`, `major`, `minor`, `nit`). The
effective severity is the higher of the minimum and what the reviewer reported. An unknown ID, invalid JSON or an empty
review of a non-empty diff counts as a blocker. `REVIEW.local.md` may add types or raise minimums, never lower them.

Limit: this stops a finding from being downgraded. It cannot detect a problem the reviewer never mentioned, so
anything that can be checked by a rule goes in the static checks that run first.

## 11. Maintain loop

`bands.yaml` defines each metric's bands by business-day type (normal, Monday, month-end, weekend, holiday) from a
versioned calendar, with a minimum sample count before a band is active. A scheduled job compares metrics without any
model. Tiers: log, investigate read-only, act through a pre-approved route. A breach writes an incident record and one
draft `intent.md` as a PR, grouped by failure signature and limited per week. A person triages it. Upward feedback to
L2 carries signatures and counts, never agent prose; Phase 0 only defines that record.

## 12. Deviations and open assumptions

| # | Deviation or assumption | Effect | Closed by |
| --- | --- | --- | --- |
| D1 | SBOM, cosign, SLSA provenance, OCI blueprint and a separate policy repository are absent | Your phase plan puts them in Phase 1; base images are already pinned by digest | Phase 1 |
| D2 | MLflow is not used | Batch ELT trains and serves no model | Phase 1, `rag-agent` |
| D3 | Staging is temporary and production is simulated | Proves the mechanism, not long-running operation | A lasting cluster |
| D4 | One person holds every human role | `elevated` and `regulated` routing is tested, but real separation is not | A second person |
| D5 | ZDR is unproven | Runs above `internal` are refused | A ZDR agreement |
| D6 | GitHub push rulesets do not cover public repositories | Path limits rest on the patch applier and lock hashes | Accepted |
| D7 | App federation is in preview | It may change; fallback in section 6 | General availability |
| D8 | Protected paths are wider than you listed (`policy/`, `gates/`, `changes/`, manifest, agent instructions) | Without this the Builder could edit its own judge | Accepted, unless you object |
| D9 | Bands are tested on generated history | There is no real history yet | Live operation |
| D10 | `verify.sh` replays recorded agent output, so it is repeatable and free | It proves the gates, not agent skill. The live run (AC-19) is separate evidence | By design |
