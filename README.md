# Meta-Factory-CC

A software factory that builds software factories for data pipelines and AI/ML workflows.

**Status: Phase 0, in progress.** This repository currently holds the golden `batch-elt` child factory, being built by
hand. It does not yet run agents or deploy anything. Phase 1 turns it into a blueprint.

| Read | For |
| --- | --- |
| [Intent](changes/0001-golden-batch-elt/intent.md), [spec](changes/0001-golden-batch-elt/spec.md), [plan](changes/0001-golden-batch-elt/plan.md) | What Phase 0 is, how it works, what is left |
| [Feasibility result](docs/t1-feasibility.md) | What was tried on the data stack, and what is still unproven |
| [AGENTS.md](AGENTS.md) | Rules for any agent working here |

## Run the checks

Needs Linux, Python 3.12, and [OPA](https://github.com/open-policy-agent/opa/releases) 1.23 on the `PATH`.
Run as root to include the read-only mount tests, which are skipped otherwise.

```
pip install -r requirements-dev.txt
python -m gates.validate_spec changes/*
opa test policy
python -m pytest evals/gates evals/maintain
```

All claims data in this repository is generated. Never add real data.
