# T8: the runtime, staging and gate G5

`gates/staging.py` takes the commit that passed G4, deploys it to a throwaway Kubernetes cluster, exercises it, and gives
what it observed to `gates/g5.py`, which decides. An accepted change gets `release.json`: the commit, the image digest, the
measurements and the tables' state. No model is called.

| Piece | Where |
| --- | --- |
| What a pipeline runs on: dbt profile, table access, keyed hash, lineage and traces | `infra/runtime/` |
| The one image recipe. A Builder supplies a pipeline folder and cannot add a package or a build step | `infra/image/` |
| Staging and the production stand-in, applied by OpenTofu. It refuses an image that is not named by digest | `infra/staging/` |
| Data delivery: claims on time, then corrections, then every day again | `fixtures/scenario.py`, `infra/staging/accept.py` |
| A hand-written pipeline to test all this with. No agent can see it | `evals/reference/` |

## What G5 checks

| Check | A failure means |
| --- | --- |
| Both Dagster containers run the digest that was built, and its label names this commit (AC-12) | Halt |
| Five new staging pods never reach the production store, nor does one that keeps trying while a new production pod starts. Production's own pods do (AC-13) | Halt |
| Every day ran in each of the three phases, through Dagster's own backfill | Back to the Builder |
| Corrections change the output, and running everything again does not (AC-10) | Back to the Builder |
| Tables are partitioned as the spec says, hold no forbidden column, and read the same in a second Iceberg implementation | Back to the Builder |
| Every run left its lineage events and a trace naming this commit | Back to the Builder |
| Run time, freshness and success rate are within the spec's `slos`, and the spec's `evals` pass on the staging tables | Back to the Builder |
| No identifier, and none of the cluster's passwords, in any log, Dagster's database or telemetry | Back to the Builder |

Anything that was not observed counts as a failure. The cluster and its passwords are deleted afterwards.

`staging_run_minutes` is the time spent running in the slowest phase. `freshness_minutes` runs from delivery to the last
table written.

## Checked

`.github/workflows/staging.yml` runs one whole factory run with recorded agents, from the approved sample spec to an
accepted deployment, on a GitHub-hosted runner. It then attacks the same cluster: another image is put into the deployment,
a tag is moved, an identifier and a password are planted in a log, and the network rules are removed. Each is noticed.

A second job gives the locked tests three pipelines that mishandle history (append instead of merge, keep the first version,
ignore late corrections). All three are refused, and the reference passes.

G5's 26 rules were removed one at a time. Each removal turned a test red.

## Differences from the approved spec and plan

- **Builders do not write a Dockerfile.** The spec lists one in the pipeline folder. One factory-owned recipe leaves less to
  attack and to review.
- **`dagster-dbt` is not used.** An asset calls `run_partition`, which runs dbt and reports lineage, so the same call works
  in tests and in staging.
- **Lineage events are written by the runtime**, in OpenLineage's format, not by the OpenLineage dbt wrapper.

## Limits

- **A pipeline reports its own lineage and traces.** Its code shares a process with the runtime, so hostile code could fake
  them. G5 reads the tables, images, logs and network from outside.
- **The log search finds known shapes**: the synthetic data's identifiers and this cluster's passwords.
- **Pods beside the stores wait up to 60 seconds for a first connection** before they start. The network probes do not wait, so
  they still see a pod's first moments. A production pod may fail its own first tries, but must then get through ten times in a row.
- **Production is a stand-in** in the same cluster. A real one needs the same rules on its own side.
- **Nothing survives the run.** The images of an accepted change are kept for [production](t10-production.md).
- One cluster size and about 1,200 claims were tested. Larger data was not.
- A pass through G5 takes most of a run's time, so three returns from G5 could take about an hour.
