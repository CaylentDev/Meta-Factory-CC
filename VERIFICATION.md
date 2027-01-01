# Verification, Phase 0

For an auditor who does not trust the people or agents that built this. Phase 0 is the golden `batch-elt` factory. The
criteria are in [the spec](changes/0001-golden-batch-elt/spec.md).

## Reproduce it

| Command | Covers | Needs |
| --- | --- | --- |
| `./verify.sh` | Level L: gates, locks, agents' confinement, policy, and 33 seeded faults. About 8 minutes | Linux, root, Python 3.12, and the tools that [`ci.yml`](.github/workflows/ci.yml) installs |
| `./verify.sh --cluster` | Adds level C: staging, network isolation, promotion and rollback on a throwaway Kubernetes cluster | Also Docker, kind, kubectl, OpenTofu and [`requirements.txt`](infra/image/requirements.txt) |
| `./verify.sh --live` | Adds level G: the settings in force on GitHub, and what the last runs did | Also `GH_TOKEN`, with read access to the repository and its Actions, and the two steps below |

[Verify everything](https://github.com/CaylentDev/Meta-Factory-CC/actions/workflows/verify.yml) does all three on GitHub. No command calls a model.

**Before `--live`, for the commit you verify:**

1. As an administrator of the repository, run `GH_TOKEN=$(gh auth token) python3 -m gates.controls confirm` (Python 3.11 or newer). GitHub shows who may bypass the
   ruleset only to administrators, and no workflow is one. This records an empty list as a commit status under your login. It
   counts for this commit and this version of the ruleset only, and refuses if the list is not empty or not shown.
2. Run [Prove the controls](https://github.com/CaylentDev/Meta-Factory-CC/actions/workflows/prove-controls.yml). Its result counts for this commit, for the ruleset as it is now, and for seven days.

**Reading the report.** `verification-report.json` follows [`schemas/report.schema.json`](schemas/report.schema.json).

- The exit code is 0 only if every requested check passed. A skipped, missing or thinned-out test is not a pass.
- An attack counts only if the matching positive check passed too, because a gate that refuses everything proves nothing.
- `seeded_fault` entries remove one defence from a copy of the repository. They pass when the tests go red.
- `fingerprint` covers everything but durations. The same commit with the same findings gives the same fingerprint.
- Accept a report as evidence for a commit only if `dirty` is `false`.

[`evals/checks.yaml`](evals/checks.yaml) maps criteria to tests, and [`evals/faults.yaml`](evals/faults.yaml) lists the faults. Start there if
you suspect that a check is weaker than its name.

## Exit criteria

| | Claim | Proven by | State |
| --- | --- | --- | --- |
| EX1 | The sample pipeline goes from approved spec to staging with no human step | AC-19.G, AC-10.C, AC-12.C | Done once by real models: [run](https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/52900119455), [its pull request](https://github.com/CaylentDev/Meta-Factory-CC/pull/30). Check AC-19.G reads both |
| EX2 | The Build agent cannot change `evals/`, `contracts/` or protected paths | AC-03.L, AC-04.L, AC-05.L | Passes locally |
| EX3 | OPA refuses an over-classified spec, and G0 refuses a lower class or masked data that its policy owner did not approve | AC-02.L | Passes locally |
| EX4 | Nothing reaches `main` or production without a person | AC-14, AC-15, levels L and G | Shown on GitHub: [no bot could merge or push](https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/52914473943), and [the release waited for the release manager](https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/52915414907). It holds as long as the level G checks pass |

This table was written by hand on 2026-12-31. The report is the authority.

**About the live run.** It took 52 minutes and 30 model calls, for $2.16. The plan and the code each passed on the first try. It was the
sixth start and the first to finish. Of the other five, two halted because the spec was merged without an approving review, and one
each because Claude Code refused a schema, a withheld identifier ended the run, and the plan was refused. Each led to a change in the
factory, and the refused plan also to clearer answers in the spec. So it shows that the factory can do this, not how often it will.

## Invariants

### 1. Three tiers

| Rule | Enforced in | Workflow step | Attacked by |
| --- | --- | --- | --- |
| L1 states what it may handle | `factory-manifest.yaml`, `schemas/factory-manifest.schema.json` | G0 in `factory-run.yml` | AC-01.L.neg.1 |
| L0 is a pipeline that comes from an approved spec | `gates/start.py`, `gates/g0.py`, `schemas/spec.schema.json` | `approval`, then G0 | AC-01.L.neg.1, AC-02.L.neg.1 |
| L2 stamps out L1 | Nothing yet | | Phase 1 |

### 2. Autonomy, and separation of duties

| Rule | Enforced in | Workflow step | Attacked by |
| --- | --- | --- | --- |
| From approved spec to staging, no person is needed | `gates/factory.py` | `factory-run.yml`, `build` | AC-19.L.neg.1 |
| Tests are written by another agent, which never sees an implementation | `policy/data/stages.json`, `gates/workspace.py`, `.claude/agents/test-author.md` | First step of the run | AC-06.L.neg.1 |
| `evals/` and `contracts/` stay locked through Build and Fix | Hook `gates/path_guard.py`; read-only mounts `gates/run_confined.sh`; `gates/apply_patch.py`; hashes in `gates/lock.py` | Every agent call, then G2 to G5 | AC-03.L.neg.1 to 3 |
| A hook that fails blocks | `gates/managed-settings.json` | Every agent call | AC-04.L.neg.1 and 2 |
| Tests must fail before the build | `gates/testrun.py` | Step `red` | AC-07.L.neg.1 |
| A plan is checked, and reviewed by an agent or a person according to risk | `gates/g1.py` | G1, G1b | AC-08.L.neg.1, AC-09.L.neg.1 and 2 |
| A reviewer cannot play a finding down | `REVIEW.md`, `gates/review.py` | G1b, G4 | AC-11.L.neg.1 and 2 |
| Staging runs exactly what passed | `gates/staging.py`, `gates/g5.py` | G5 | AC-12.C.neg.1, AC-12.L.neg.1 |
| A person approves each merge | `.github/CODEOWNERS`, `.github/rulesets/main.json`, `gates/merge_check.py` | `merge-check.yml` | AC-14.L.neg.1 and 2, AC-14.G.neg.1 |
| The release manager approves production, and a bad release is undone | `gates/release.py`, `gates/production.py` | `production.yml` | AC-15.L.neg.1 and 2, AC-15.C.neg.1 |
| Bots are GitHub Apps with short-lived tokens. No personal token exists | `policy/data/identities.json` | Token steps in `factory-run.yml` | AC-20.L.neg.1, AC-20.G.pos.1 |

### 3. Policy and blast radius

| Rule | Enforced in | Workflow step | Attacked by |
| --- | --- | --- | --- |
| Data above the factory's class is refused, and regulated data must be synthetic | `policy/classification.rego` | G0 | AC-02.L.neg.1 and 2, `policy/tests/` |
| A spec cannot appoint its own owners. The product owner, and the policy owner of every concern, approved it on GitHub. Only the owner of data policy can lower a class or allow masked data | `gates/g0.py`, `policy/classification.rego`, `policy/data/people.json` | G0 | AC-02.L.neg.3 |
| The Build agent cannot touch protected paths | `policy/data/protected_paths.json`, `gates/apply_patch.py` | Every patch, and again in `publish` | AC-05.L.neg.1 and 2, AC-14.L.neg.1 |
| Identifiers never reach a model or a log | `gates/gateway.py`, `gates/redact.py` | Every model call and tool result | AC-17.L.neg.1, AC-17.C.neg.1 |
| Models: only two are allowed, with a cost cap | `policy/data/models.json`, `gates/gateway.py` | Every model call | `evals/gates/test_gateway.py`, in the suite check |
| Staging cannot reach production data | Two NetworkPolicies in `infra/staging/manifests/` | G5 | AC-13.C.neg.1 |
| The maintain loop drafts, and a person decides. Feedback carries signatures and counts only | `bands.yaml`, `maintain/detect.py` | Run by hand in Phase 0 | AC-16.L.neg.1 and 2 |
| Signed builds, SBOM and provenance | Nothing yet | | Phase 1 |

### 4. Open standards

| Rule | Enforced in | Workflow step | Attacked by |
| --- | --- | --- | --- |
| dbt, Dagster, Iceberg behind a REST catalog, S3 and OpenLineage | `infra/runtime/`, `infra/image/` | G5 reads each table with a second Iceberg implementation | AC-10.C.neg.1 |
| Any Kubernetes cluster will do | `infra/staging/main.tf` takes a kubeconfig | G5 | **Not tested** on a second kind of cluster |

## Deviations

D1 to D10 are in [section 12 of the spec](changes/0001-golden-batch-elt/spec.md). Those found while building:

| Deviation | Why | More |
| --- | --- | --- |
| Builders write no Dockerfile, and `dagster-dbt` is not used | One factory-owned image recipe leaves less to attack | [T8](docs/t8-staging.md) |
| Lineage events are written by the runtime | The same call then works in tests and in staging | [T8](docs/t8-staging.md) |
| The accepted images travel as a workflow artifact, not through a registry | Signing and a registry are Phase 1. The digest is checked either way | [T10](docs/t10-production.md) |
| Some test files have other names than the plan gave them | The plan was written first. `evals/checks.yaml` has the real ones | |
| Live checks of GitHub are code in `gates/live.py`, not tests under `evals/github/` | They read a result, and need a token that tests should not have | |

## Assumptions, and what to doubt

1. **One person holds every human role** (D4). Separation between people is not shown, only between people and bots.
2. **Any tool signed in as `BreakthruDevelopment` can act as that person.** The Claude GitHub App has to be removed before EX4 is
   claimed. The report cannot see whether it was: check
   [the installed Apps](https://github.com/organizations/CaylentDev/settings/installations) by hand.
3. **GitHub enforces its own settings.** Level G reads them, and `prove-controls.yml` attacks them with each App. That nobody may
   bypass the ruleset rests on an administrator's `confirm`, and on GitHub changing `updated_at` with every edit.
4. **Recorded agents stand in for real ones** at levels L and C (D10). They prove the gates, not the agents' skill.
5. **A pipeline reports its own lineage.** Hostile code could fake it. G5 reads images, tables, logs and network from outside.
6. **The redactor knows the synthetic data's shapes.** It would miss other identifiers, or encoded ones.
7. **No agreement on zero data retention exists**, so runs above `internal` are refused (D5).
8. **The same agent wrote the factory and its tests.** Seeded faults show that the tests notice the listed removals, not that
   nothing was left out. That is what a second auditor is for.

## The first outside audit, 2026-12-31

A second AI harness audited commit `0843e99` and reported ten findings. All ten held, and all are fixed.

| Finding | Fix | Shown by |
| --- | --- | --- |
| F-01, F-05, F-06: a spec could name its own policy owner or product owner, who never had to approve | Owners must be listed in `policy/data/people.json`, and must have approved the spec on GitHub | AC-02.L.neg.3, two seeded faults |
| F-02: a bypass list that GitHub hid counted as empty | It fails unless an administrator confirmed this version of the ruleset for this commit | AC-14.L.neg.2, a seeded fault |
| F-03: a pipeline called `production` or `reference` owned the factory's tests | Both names are reserved. A test compares the list with the folders in `evals/` | AC-05.L.neg.3, a seeded fault |
| F-04: the proof of the live run trusted names in commits | It asks GitHub who pushed, compares the whole link, and checks that the run signed in to a model and built `claims_enrichment` | AC-19.L.neg.1, a seeded fault |
| F-07: an old control proof counted | It must be of this commit, newer than the last edit of the ruleset, and at most seven days old | AC-14.L.neg.3, a seeded fault |
| F-08: G0 read the manifest from disk | It reads the one on `main`, as it does for the spec | AC-02.L.neg.4 |
| F-09: self-approval of releases was not checked above the standard tier | It must be off there. It is allowed in the standard tier (section 9 of the spec) | AC-15.L.neg.1 |
| F-10: the hook's settings were read, not tried | The real Claude Code runs against hostile project settings and a broken hook | AC-04.L.neg.2, AC-04.L.seeded_fault.1 |

F-04 suggested the account that GitHub shows as a commit's author. That comes from the email in the commit, which anyone can write too, so the
check uses the record of pushes instead.

### Its recheck, 2027-01-01

The same harness rechecked commit `04dc342`. It found nine of the ten fixed, F-10 partly fixed because of N-02, and three smaller problems.

| Finding | Fix | Shown by |
| --- | --- | --- |
| N-01: the owner of any policy area could approve a declassification or masked data | Only the owner of data policy can | AC-02.L.neg.3, a seeded fault |
| N-02: the new test of F-10 failed with bubblewrap 0.12.0, which cannot start under a folder that the agent may not list | The test's workspace is now where a real run has it. Passes with 0.9.0, 0.12.0 and 0.13.1 | AC-04.L.neg.2 |
| N-03: `exceptions: null` crashed part of G0, and logins were compared by case | Both handled. Through G0 as a whole, the schema already refused such a manifest plainly | `test_g0.py`, in the suite check |
