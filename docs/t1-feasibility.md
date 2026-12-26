# T1 feasibility: result (2026-12-25)

**The data stack works, and all of it fits on one GitHub-hosted runner.** One finding changes the design: production must
refuse staging traffic itself, because staging's own egress rule starts about a second late for a new pod.

| Question | Result |
| --- | --- |
| Can dbt write Iceberg through DuckDB and a REST catalog? | Yes. An incremental `merge` model, partitioned by `day(service_date)`, created and updated |
| Does a rerun create duplicates? | No. Three runs of 1,000 rows, the last with changed values, left 1,000 rows, 1,000 distinct keys and the new total |
| Is the result real Iceberg? | Yes. Read back with PyIceberg, a separate implementation |
| Do time travel and rollback work? | Yes, on a PyIceberg-written table: the old snapshot was readable, and rollback restored its rows and total. Rollback of the dbt-written table passed in the cluster run |
| Does Dagster run the model as a daily partition? | Yes, with Postgres storage, in about 7 seconds |
| Memory | About 0.85 GB for Dagster (webserver and daemon), Lakekeeper, SeaweedFS and Postgres together, idle. The cluster itself is not included |

Versions: dbt-core 1.12.8, dbt-duckdb 1.12.0, DuckDB 2.0.1, PyIceberg 0.12.0, Dagster 1.13.35, Lakekeeper 0.15.3,
SeaweedFS 4.59, Postgres 17.

## What this changes

1. **SeaweedFS must be 4.x.** Version 3.33 stored the upload framing inside the files, so every Iceberg file it held
   was corrupt. 4.59 does not. The version is pinned and G5 will read a file back.
2. **DuckDB's extensions must be baked into the image** (`httpfs`, `avro`, `iceberg`), with checksums. DuckDB otherwise
   downloads them over plain HTTP at run time, which the staging network policy blocks.
3. **dbt prefixes schema names** (`marts` became `main_marts`). The pipeline needs the usual `generate_schema_name`
   override so that contract names match.
4. **An unchanged rerun still writes a new snapshot.** Row results are the same, but snapshot counts are not a sign of
   changed data, and old snapshots need expiry.
5. **Lakekeeper's image is published on quay.io.** We used its GitHub release binary, which works.
6. **Pick snapshots by sequence number, never by list position.** Lakekeeper returns a table's snapshots in no particular
   order. In 12 test tables, the first one listed was the oldest only once; sorting by sequence number was right every
   time. The spike's rollback used the first one listed, so it passed once by luck and then failed twice. T8's rollback
   must name the snapshot it recorded before the deploy.

## Cluster half: passed on a hosted runner

One GitHub-hosted runner (4 CPUs, 16 GB) holds the whole stack. Figures from the run on commit 992ca32.

| Check | Result |
| --- | --- |
| Images built and cluster ready | 62 s |
| All services ready | 127 s |
| Three dbt runs in Dagster and one rollback finished | 171 s |
| Total, including network checks | 277 s |
| Peak memory on the runner | 2.7 GB of 16 GB (0.9 GB was in use before the start) |

The generated table is small (1,000 rows), so memory for a larger sample is not measured.

**A new pod is not covered by its own egress rule at once.** With only the staging egress rule, a new pod reached the
production store on its first two tries, then was refused on the next 22 (one try about every half second). kind's network
plugin applies rules shortly after a pod starts. An egress rule alone therefore does not meet the spec's isolation requirement.

**Fix:** production also has an ingress rule that accepts only its own pods. With both rules, five new staging pods were
refused from their first try. T8 must keep both rules, and its negative test must probe from pod start. Not tested: a
*production* pod that has just started, whose own ingress rule could lag in the same way. T8 must cover that case.

**Service variables:** pods need `enableServiceLinks: false`, or Kubernetes sets `S3_PORT` and SeaweedFS exits.

kind does not run in the development sandbox, because container processes there may not lower `oom_score_adj`.
