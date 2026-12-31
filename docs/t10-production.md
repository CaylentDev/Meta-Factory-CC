# T10, part 2: production

Merging a pipeline does not release it. It starts `production.yml`, which waits for the release manager. **Production is
simulated in Phase 0**: a namespace in a throwaway cluster, with its own data store. Each release starts from an empty one.

| Step | What must be true |
| --- | --- |
| **Find** | The merge's second parent has an acceptance from `factory-run.yml` on `main`. The run's files pass every check of `gates/publish.py` again, and `main` still holds the pipeline, tests, contracts, fixtures and infrastructure that staging accepted |
| **Gate** | The `production` environment has only release managers as reviewers, no administrator bypass, and only the branch `main`. Above the `standard` tier, nobody may approve their own release |
| **Wait** | The release manager named in `policy/data/people.json` approves. The job then asks GitHub who approved this run, and checks the files again |
| **Shadow run** | The accepted image, found by digest and never rebuilt, processes a copy of production's inputs in a separate warehouse. The spec's thresholds hold, and production did not change |
| **Promote** | The old pipeline stops, the new one starts and runs every day |
| **Check** | The thresholds hold in production, and its tables equal the shadow run's |
| **Undo** | Otherwise the pipeline stops, each table returns to the snapshot recorded before, its rows are read and compared, and the old image starts. After a bad first release the tables are dropped and nothing runs |

GitHub creates a missing environment, without protection, when a job first names it. That is why the gate runs before the
job that names `production`, and why the job itself asks who approved.

A release that is refused or undone fails the workflow and opens an issue labelled `needs-human`. `ROLLBACK FAILED` means
production is not as it was, and a person must look.

## Set up the approval (part of H4)

Under [Environments](https://github.com/CaylentDev/Meta-Factory-CC/settings/environments), create `production`, in lower case, then:

1. Turn on **Required reviewers** and add only `BreakthruDevelopment`. Leave **Prevent self-review** off: you are the only
   release manager, and merging the pull request counts as starting the release.
2. Turn off **Allow administrators to bypass configured protection rules**.
   Click **Save protection rules**. Nothing in steps 1 and 2 is kept without it.
3. Under **Deployment branches and tags**, choose **Selected branches and tags** and add the branch `main`.

`prove-controls.yml` then checks these settings together with the ruleset.

## Checked

- The five steps ran against real Iceberg tables in local containers. A good first release was promoted, a bad first release
  was taken out, a bad second release was stopped by its shadow run, and one that misbehaved only in production was undone:
  same snapshots and same rows as before.
- `evals/production` repeats this on a Kubernetes cluster in GitHub Actions, starting from the files that a staging run left.
- 41 defences in the release code, its workflow and the image hand-over were removed one at a time. All now turn a test red;
  two needed a new test first.
- The settings check and the approval check are tested against a GitHub that lives in memory.

## Limits

- **The approval on GitHub needs the environment above.** The latest run of `production.yml` shows whether it has been tried.
- **A rollback restores rows, not the shape of a table.** A release that would change an output's columns or partitions is
  refused, and needs a person.
- **A release may only add to history that it would also rebuild.** Production must equal a build from scratch, so a pipeline
  that starts dropping rows it used to keep is undone, because a merge leaves the old rows in place.
- **Each table is restored on its own.** A reader could see one table restored and another not, for a few seconds.
- **Inputs are never rolled back**, because they belong to the source systems. If a pipeline writes to one, the result is
  `ROLLBACK FAILED`.
- **The shadow run shares production's data store**, in a warehouse of its own. Code that reached for the production
  warehouse would be noticed by the check that nothing changed, not prevented.
- **Images are kept as a workflow artifact** for 30 days, not in a registry. A registry with signed images belongs to Phase 1.
