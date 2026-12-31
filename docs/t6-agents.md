# T6: agents, workspaces and the model gateway

`gates/run_agent.py` runs one agent for one stage: it exports a folder, runs the agent, and returns a patch. The patch
applier still decides whether any of the patch is accepted.

| Part | What it does |
| --- | --- |
| `policy/data/stages.json` | What each stage may see and write. Anything not listed is hidden, so a new file is hidden by default |
| `gates/workspace.py` | Exports those files from a commit, with no git history, and collects only the writable paths afterwards |
| `gates/run_confined.sh` | Unprivileged user, read-only mounts, private process list, and a network that leads only to the gateway. The full repository is covered up |
| `gates/gateway.py` | Holds the credential in another process. Model and field allowlist, identifiers removed, spending cap, log without content |
| `.claude/agents/` | Four roles. Sonnet 5.6 writes, Opus 5.6 reviews. Reviewers have no shell and no write tool |
| `replay` adapter | Uses recorded files in place of a model, through the same steps |

## What the tests prove

They run the real Claude Code 2.1.358 against a scripted model, so they cost nothing and repeat exactly. **They prove
the confinement, not the agents' skill.** Real models ran in [the live run](https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/52900119455).

- **AC-04:** with a hook that crashes, hangs or is missing, Claude Code blocks the write, including an allowed one.
- **AC-06:** the Test Author cannot find an implementation in its workspace or in the repository on the same machine.
- **AC-17, log half:** identifiers in tool output are removed before the model sees them, and never reach the log.

Nine defences were removed one at a time. Eight turned a test red at once. Removing the network isolation did not, because
Claude Code's own sandbox hid the gap. A test now checks that layer by itself, and it goes red.

## Differences from the spec

| Spec | Built | Reason |
| --- | --- | --- |
| Gateway redacts in both directions | Requests are redacted. A response with an identifier is **withheld whole**. The agent gets a note in its place, and the sixth one ends the run | The model only sees redacted text, so such a value is made up, usually as test data. An edited response could leave a wrong value in a file without anyone noticing |
| Test Author may write `evals/**` | Only `evals/<pipeline>/**` | `evals/` also holds the factory's own tests |

## Limits

- The redactor knows the shapes the synthetic data uses. It cannot recognize an unlabelled birth date, or an identifier
  that has been encoded.
- The spending cap uses list prices checked on 2026-12-25 (`policy/data/models.json`) and a rough upper estimate for each
  request. A price change needs an edit there. The Console spending limit (H5) is the second stop.
- Opus 5.6 needs 30-day data retention, so a factory that requires zero retention must use another model.
- The runner needs `kernel.apparmor_restrict_unprivileged_userns=0`, or Claude Code's shell sandbox cannot start.
