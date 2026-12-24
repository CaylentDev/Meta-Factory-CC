---
id: "0001-golden-batch-elt"
title: Golden child factory for batch ELT pipelines
status: accepted
requested_by: Michael
phase: 0
repo: Meta-Factory-CC
source: project request, 2026-12-24
---

# Intent: golden `batch-elt` child factory

## Problem

We want a meta-factory (L2) that stamps out child factories (L1), each of which turns an approved spec into tested
software running in staging (L0). A generator built before there is one working child factory would only copy guesses.
So Phase 0 builds one child factory by hand and proves it. Phase 1 turns it into a blueprint.

## Outcome we want

A person approves a spec for a batch ELT pipeline. With no further human step, the factory writes the tests, plans,
builds, reviews and deploys the pipeline to staging, and leaves evidence. It then stops: nothing reaches `main` or
production until a person says so.

## Who it is for

- **Product owner:** approves the spec, and later the merge.
- **Policy owners:** resolve the concerns a spec raises about data, security or cost.
- **Release manager:** authorizes production.
- **Auditor (a second AI harness):** re-runs the gates and checks each claim against a file and a test.

## Success: the four exit criteria

| # | Criterion |
| --- | --- |
| EX1 | One sample pipeline, claims enrichment ELT, goes from approved spec to staging with zero human steps |
| EX2 | A negative test proves the Build agent cannot change `evals/`, `contracts/` or any protected path |
| EX3 | A negative test proves OPA rejects a spec classified above the factory manifest |
| EX4 | Merge to `main` and production deploy both stay blocked without human authorization |

## Constraints

- Six stages with committed artifacts: Plan, Design, Build, Test, Deploy, Maintain.
- Synthetic data only. No real claims data, at any time, in this repository.
- The runtime and data plane stay cloud-agnostic. GitHub Actions is the control plane, behind an adapter.
- No static personal access tokens and no machine users.
- Every gate has a local or CI test, and `verify.sh` reports them as JSON.

## Not in Phase 0

The Copier blueprint, `rag-agent` profile, separate policy repository, SBOM, signing and provenance (Phase 1).
Fleet evals, canary rings and drift detection (Phase 2). A real production environment.

## What would make us stop

- The staging stack does not fit on one CI runner (tested first, plan task T1).
- The Build agent can defeat the lock by any route we can find.
- GitHub cannot tell a human approval from an agent's (see `spec.md`, section 9).
