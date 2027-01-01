# T7: gates G0 to G4 and the fix loop

`gates/factory.py` takes an approved spec to a change that is ready for staging, or stops for a person. It moves no
branch and pushes nothing: the result is a commit, and the workflow (T10) decides what to do with it.

| Gate | Passes when | If not |
| --- | --- | --- |
| **G0** `g0.py` | Schema and OPA pass with the manifest on `main`. `policy/data/people.json` lists every owner the spec names. A code owner and the product owner approved this exact version, and so did the policy owner of every flagged concern, and the owner of data policy for a declassification or a masked data exception | Halt, before any agent runs |
| **Red** `testrun.py` | Every criterion has a test, all tests can run, and each criterion has one that fails with nothing built | Halt |
| **G1** `g1.py` | The plan stays in the allowed paths, answers the five design questions, and maps every criterion to a test that exists and carries its number | Back to the Builder |
| **G1b** `g1.py` | Standard tier: the reviewer agent finds no blocker. Any other tier: never, a person must review | Back to the Builder. Any other tier: halt |
| **G2** `testrun.py` | The same tests as at the lock, no fewer, all pass. Skipped is not passed | Back to the Builder |
| **G3** `testrun.py` | Every number in the spec's `evals` was measured and meets its threshold | Back to the Builder |
| **G4** `static_checks.py`, `review.py` | No credential, identifier, unpinned base image or reference to the tests; then no blocker from the reviewer agent | Back to the Builder |

- The lock hashes are checked again before G3, before G4 and before G5. A change there halts the run.
- A failed gate returns to the Builder at most `limits.fix_attempts` times for the plan and again for the build, with the reasons in `.factory/failure.json`.
- A malformed review, an agent that says it is blocked, and any unforeseen error halt the run.
- `run.json` records every step. `halt.json` says what stopped it and what a person must do.

`REVIEW.md` lists finding types with a minimum severity. The gate raises a finding to its minimum and never lowers one.
`REVIEW.local.md` can add types or raise a minimum.

## Checked

Tests run the whole factory on a two-criterion pipeline with recorded agents. Eleven defences were removed one at a time.
Ten turned a test red. The eleventh, refusing skipped tests, did not, so a test now has pipeline code skip its own test.

## Limits

- **Pipeline code and tests share a process.** Code written to deceive could fake a passing result. The run is confined
  and offline, and the reviewer looks for `test-gaming`, but no rule can rule it out.
- **The credential scan knows common shapes only.** It is not a full secret scanner.
- G4 checks that base images are pinned. Building the image is part of T8, with the deploy.
- G0 judges approval evidence that the workflow collects from GitHub. Collecting it is T10. Until then the evidence is a file.
- A person's approval of a plan on a higher tier cannot be recorded yet, so those runs always stop at G1b.
- **Real models have passed all gates once**, in [one run](https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/52900119455) of one spec. That run needed no return to the Builder, so a return
  to a real Builder is untested. Recorded agents prove the gates, not the agents.
