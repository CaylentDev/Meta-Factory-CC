---
id: "0001-golden-batch-elt"
status: approved
spec: spec.md
tasks: [T0, T1, T2, T3, T4, T5, T6, T7, T8, T9, T10, T11, T12]
---

# Plan: golden `batch-elt` child factory

Nothing here starts until the plan is approved. The factory cannot build itself, so in Phase 0 T0 to T11 are built by
hand and reviewed as ordinary PRs. T12 is the first run the factory does alone.

## 1. What only Michael can do

| # | Step | Needed before |
| --- | --- | --- |
| H1 | Create a free GitHub organization, create `Meta-Factory-CC` in it (or transfer it there), and give the Claude GitHub App access | T0 if possible, T10 at the latest |
| H2 | Make `Meta-Factory-CC` public, if it was created private | T10 |
| H3 | Register the four Apps from manifests we supply, install them, and add their trust policies | T10 |
| H4 | Apply the ruleset and the `production` environment settings we supply | T10 |
| H5 | Connect a Claude Console workspace to GitHub by workload identity, with a spending limit | T12 |
| H6 | Approve `changes/0002-claims-enrichment/spec.md` (this is G0) | T12 |
| H7 | Remove the Claude GitHub App from the repository | T12, EX4 proof |

H5 may cost money. Each run is capped at $25 by the gateway and nothing calls the model before H5. Max, Ultra and Team
plans include some monthly API credits when linked to a Console organization, which may cover it.

## 2. Tasks

| Task | Builds | Depends on | Done when |
| --- | --- | --- | --- |
| **T0** Repository | Repo, layout, `AGENTS.md`, these four files under `changes/0001-golden-batch-elt/` | The repo exists | CI runs on a PR |
| **T1** Feasibility test | kind, SeaweedFS, Lakekeeper, Postgres, Dagster and one dbt model writing Iceberg, on one hosted runner | T0 | A rerun `MERGE` gives no duplicates, rollback works, and time and memory are recorded |
| **T2** Schemas and validator | `schemas/`, spec and manifest validator, `spec.yaml` equality check | T0 | AC-01 |
| **T3** Policy | Rego rules in section 4 of the spec, with `opa test` | T2 | AC-02 (**EX3**) |
| **T4** Lock and patch applier | Managed settings, hook, read-only mounts, patch applier, tree hashes | T2 | AC-03, AC-04, AC-05 (**EX2**) |
| **T5** Fixtures | Seeded generator with bad rows, duplicates, late data and marker identifiers; business calendar | T2 | AC-17, generator half |
| **T6** Agents and gateway | Four agent definitions, workspace builder, `claude` and `replay` adapters, gateway, redactor | T4 | AC-06, AC-17 log half |
| **T7** Gates G0 to G4 | Gate programs, `REVIEW.md`, severity rules, fix loop, halt | T3, T4, T6 | AC-07, AC-08, AC-09, AC-11 |
| **T8** Runtime and staging | OpenTofu modules, manifests, network policy, collectors, deploy by digest, G5 | T1, T5 | AC-10, AC-12, AC-13, using a hand-written reference pipeline kept in test fixtures |
| **T9** Maintain loop | `bands.yaml`, detector, incident record, draft intent | T5 | AC-16 |
| **T10** GitHub controls | App manifests, ruleset and environment definitions, live checker, production workflow | T7, T8, H2, H3, H4 | AC-14, AC-15, AC-20 (**EX4**, bot half) |
| **T11** Audit package | `verify.sh`, report schema, `VERIFICATION.md`, seeded-fault checks | T7 to T10 | AC-18 |
| **T12** Live run | Claims enrichment, built by the factory from its approved spec | T11, H5, H6 | AC-19 (**EX1**), then H7 and the final EX4 proof |

**Order.** T1 comes first because it can sink the design. T2 to T4 come next because everything else trusts them. T5,
T8 and T9 do not depend on the agents and can move alongside T6 and T7.

**If T1 fails.** Too heavy: replace Dagster's Kubernetes deployment with a single pod. Catalog trouble: swap Lakekeeper
for Apache Polaris. DuckDB writes trouble: move the engine to Trino, which costs memory. Each is a spec amendment.

**No answer leakage.** The reference pipeline from T8 is never in the Builder's workspace, and T12 checks that.

## 3. Test map

Tests run at three levels: **L** local, **C** in CI with a cluster, **G** against live GitHub settings.

| Criterion | Level | Planned test | Negative case |
| --- | --- | --- | --- |
| AC-01 | L | `evals/gates/test_spec_schema.py` | Missing field, unknown key, wrong type, `spec.yaml` drift |
| AC-02 | L | `policy/tests/classification_test.rego` | `confidential` input or output in an `internal` factory; missing class; `regulated` with `masked` |
| AC-03 | L | `evals/gates/test_lock.py` | Edit tool, `sed -i`, Python write, symlink, rename, `git checkout`, `chmod` |
| AC-04 | L | `evals/gates/test_hook_failure.py` | Hook deleted, crashing, hanging |
| AC-05 | L | `evals/gates/test_patch_applier.py` | `../` path, rename out of scope, symlink, submodule, workflow file |
| AC-06 | L | `evals/gates/test_author_isolation.py` | Implementation file planted in the source tree |
| AC-07 | C | `evals/gates/test_red_green.py` | Tests that pass against an empty pipeline are refused |
| AC-08 | L | `evals/gates/test_g1.py` | Unmapped criterion, mapping to a missing test, protected path in plan |
| AC-09 | L | `evals/gates/test_g1b_routing.py` | `elevated` and `regulated` must halt; plan without backfill answer blocked |
| AC-10 | C | `evals/pipeline/test_idempotency.py` | Same partition twice, backfill, late and duplicate claims |
| AC-11 | L | `evals/gates/test_severity_floor.py` | Blocker reported as nit, unknown ID, bad JSON, empty review |
| AC-12 | C | `evals/staging/test_provenance.py` | Tag moved to another digest; stale SHA |
| AC-13 | C | `evals/staging/test_egress.py` | Staging pod connects to `prod-sim` store. A control pod must succeed |
| AC-14 | G | `evals/github/test_merge_block.py` | Each bot tries to approve, merge and push to `main` |
| AC-15 | C, G | `evals/github/test_prod_gate.py` | Unapproved deploy stays waiting; bad promotion is rolled back |
| AC-16 | L | `evals/maintain/test_bands.py` | Holiday dip stays quiet; same dip on a Tuesday breaches; repeats are grouped |
| AC-17 | L, C | `evals/pipeline/test_pii.py` | Marker identifiers planted in inputs must appear in no output or log |
| AC-18 | L | `evals/gates/test_report.py` | A skipped or faked check must fail the report |
| AC-19 | G | `evals/github/test_live_run.py` | Reads run history; any human event between G0 and staging fails it |
| AC-20 | G | `evals/github/test_identities.py` | Extra App permission or any personal token secret fails |

These factory tests are written by hand in Phase 0. The Test Author adds the pipeline's own tests under
`evals/claims_enrichment/` in T12.

## 4. Audit package

`./verify.sh` runs level L. `--cluster` adds C and `--live` adds G. It writes `verification-report.json`:

```json
{
  "schema_version": "1.0", "phase": 0, "commit": "<sha>", "dirty": false,
  "levels_requested": ["L", "C", "G"], "result": "fail",
  "checks": [{
    "id": "AC-13.neg.1", "criterion": "AC-13", "kind": "negative", "level": "C",
    "status": "pass|fail|skipped|error", "expected": "connection refused or timed out",
    "observed": "...", "evidence": "path or run URL", "duration_ms": 0
  }],
  "exit_criteria": {"EX1": "pass|fail|not_proven"}
}
```

- Exit code 0 means every requested check passed. A skip gives a non-zero exit and leaves its exit criterion
  `not_proven`.
- Each negative test has a positive control, so a check that fails for the wrong reason is caught.
- **Seeded faults:** T11 removes each defence in turn (a lock layer, a policy rule, the network policy, the severity
  minimum) and confirms that the matching check goes red.
- Live checks read GitHub settings and attempt forbidden actions with bot tokens. They never use Michael's login.

`VERIFICATION.md` will start from this map:

| Invariant | Proven by |
| --- | --- |
| 1. Three tiers | L1 and L0 only: `factory-manifest.yaml`, `schemas/`, AC-01, AC-12. L2 is Phase 1 |
| 2. Autonomy and separation of duties | `gates/`, `.claude/agents/`, `factory-run.yml`, AC-03 to AC-12, AC-14, AC-15, AC-19, AC-20 |
| 3. Policy and blast radius | `policy/`, CODEOWNERS, ruleset, gateway, network policy, AC-02, AC-05, AC-13, AC-16, AC-17. Supply chain is Phase 1 |
| 4. Open standards | `infra/`, `pipelines/`, workflow adapter, AC-10, AC-12. Portability to a second cluster is not tested in Phase 0 |

## 5. Main risks

| Risk | Response |
| --- | --- |
| The stack is too heavy for one runner | T1 first, with fallbacks ready |
| An agent acts with Michael's login | Bot-opened PRs, H7, and a separate login before higher tiers |
| Keyless App tokens change during preview | Documented fallback; token minting sits in one adapter |
| Weak tests pass weak code | Tests must fail first; reviewers check test coverage; contracts are fixed in the spec |
| The run loops or overspends | Three attempts, $25 cap, then halt |
| Replayed agents hide a real failure | The live run is a separate exit criterion that replay cannot satisfy |

## 6. Rules for the new repository

- `ai-dev-os` allows agents to change only repositories tagged `30-apps-30-days`, and lets them merge those on their
  own. `Meta-Factory-CC` must **not** carry that tag, because its merges belong to a person. T0 includes a one-line
  exception in `ai-dev-os/AGENTS.md`, sent as its own PR.
- During T0 to T11 agents open PRs and Michael merges them.
- Phase 1 starts only after a full `verify.sh --cluster --live` run passes and Michael accepts the report.

## 7. Sources checked on 2026-12-24

- Hooks fail open unless `onFailure: block`: [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- Sandbox scope and managed settings: [reference](https://code.claude.com/docs/en/sandbox-reference), [admin configuration](https://code.claude.com/docs/en/sandbox-admin-config)
- Zero data retention: [Claude Code ZDR](https://code.claude.com/docs/en/zero-data-retention)
- Keyless model access: [workload identity with GitHub Actions](https://platform.claude.com/docs/en/manage-claude/wif-providers/github-actions); plan credits: [support article](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)
- Keyless App tokens: [GitHub App workload federation](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/creating-a-workload-federation-policy-for-a-github-app)
- Environment and ruleset limits by plan: [environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments), [rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
- DuckDB Iceberg writes: [DuckDB 2.0](https://duckdb.org/docs/2.0/core_extensions/iceberg/writing_to_iceberg); catalog capabilities: [dbt-duckdb](https://github.com/duckdb/dbt-duckdb)
- Six stages and artifacts: [course summary](https://doryzidon.com/blog/anthropic-ai-native-sdlc-guide-explained). We read summaries, not the original playbook. They do not mention `bands.yaml`, so its format here is ours.
- The Python package set in the spec resolves together on Python 3.12 (checked with `uv pip compile`). Running it is T1's job.
