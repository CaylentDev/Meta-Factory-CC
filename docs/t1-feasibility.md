# T1 feasibility: result so far (2026-12-24)

**The data stack works. The Kubernetes half is still unproven**, because the build sandbox cannot start a cluster. It
runs next on a GitHub-hosted runner, which is where staging will live anyway.

| Question | Result |
| --- | --- |
| Can dbt write Iceberg through DuckDB and a REST catalog? | Yes. An incremental `merge` model, partitioned by `day(service_date)`, created and updated |
| Does a rerun create duplicates? | No. Three runs of 1,000 rows, the last with changed values, left 1,000 rows, 1,000 distinct keys and the new total |
| Is the result real Iceberg? | Yes. Read back with PyIceberg, a separate implementation |
| Do time travel and rollback work? | Yes, on a PyIceberg-written table: the old snapshot was readable, and rollback restored its rows and total. Rollback of a dbt-written table is not yet tested |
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

## Still to run

kind with all services, the network policy negative test, and time and peak memory on a hosted runner.
In the sandbox, kind failed because container processes may not lower `oom_score_adj` (a missing host privilege).
