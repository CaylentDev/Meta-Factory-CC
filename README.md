# Meta-Factory-CC

A software factory that builds software factories for data pipelines and AI/ML workflows.

**Status: Phase 0, in progress.** This repository currently holds the golden `batch-elt` child factory, built by
hand. On 31 December 2026 it built [its first pipeline](https://github.com/CaylentDev/Meta-Factory-CC/pull/30) from an approved spec and ran it in staging, with no
human step in between. Phase 1 turns the factory into a blueprint.

| Read | For |
| --- | --- |
| [Intent](changes/0001-golden-batch-elt/intent.md), [spec](changes/0001-golden-batch-elt/spec.md), [plan](changes/0001-golden-batch-elt/plan.md) | What Phase 0 is, how it works, what is left |
| [Feasibility result](docs/t1-feasibility.md) | What was tried on the data stack, and what is still unproven |
| [Agents and gateway](docs/t6-agents.md) | How an agent is confined, and what its tests prove |
| [Gates and the fix loop](docs/t7-gates.md) | What each gate checks, and when a run stops for a person |
| [Staging and G5](docs/t8-staging.md) | How a change is deployed and judged, and what that does not prove |
| [Production](docs/t10-production.md) | The release manager's approval, the shadow run, promotion and rollback |
| [GitHub controls](docs/t10-github-controls.md) | The bots, the run workflow, the merge gate, and how to set them up |
| [VERIFICATION.md](VERIFICATION.md) | For an auditor: every invariant, where it is enforced, how it was attacked, and what is not proven |
| [AGENTS.md](AGENTS.md) | Rules for any agent working here |

## Run the checks

Needs Linux, Python 3.12, and [OPA](https://github.com/open-policy-agent/opa/releases) 1.23 on the `PATH`.
Run as root to include the confinement tests, which are skipped otherwise. The agent tests also need Claude Code 2.1.358,
`bubblewrap`, `socat` and a user named `factory-agent`; [CI](.github/workflows/ci.yml) shows the setup. No test calls a model.

```
pip install -r requirements-dev.txt
./verify.sh
```

It writes `verification-report.json`. [VERIFICATION.md](VERIFICATION.md) says what each check proves.

All claims data in this repository is generated. Never add real data.
