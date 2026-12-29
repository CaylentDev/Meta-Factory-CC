# The runtime every pipeline uses

The factory owns this folder. Pipelines import it and cannot change it.

## What a pipeline folder holds

    pipelines/<name>/dbt/dbt_project.yml    with `profile: factory`
    pipelines/<name>/dbt/models/...         SQL models, sources and data tests
    pipelines/<name>/definitions.py         a Dagster `defs`, with one daily-partitioned asset

- `definitions.py` calls `factory_runtime.run.run_partition(name, day)`. That runs `dbt build` for one day, sends lineage
  and a trace, and raises if any model or data test fails. The first partition must be on or before 2026-01-01.
- The day arrives in SQL as `var("partition_date")`.
- Read raw tables as dbt sources, and write outputs with `database='lake'`. The same SQL runs on a DuckDB file in tests and
  on Iceberg tables in staging.
- Set `partitioned_by=['day(<column>)']`. DuckDB files ignore it with a warning.
- dbt turns the schema `marts` into `main_marts` unless the project overrides `generate_schema_name`.
- The incremental strategy `merge` with a `unique_key` is known to work on both. Deleting in a pre-hook has not been tried on Iceberg.
- `keyed_hash(text)` is an HMAC-SHA256 whose key never appears in SQL. Use it for anything derived from an identifier.
- Runs happen one at a time: `infra/image/dagster.yaml` sets `max_concurrent_runs: 1`, and backfills obey it. Different days can run in any order, and any day can run again.

There is no image to write and no package to add: `infra/image/Dockerfile` builds every pipeline.

## What tests use

- `factory_runtime.lake.rows(sql)` returns a list of dicts. Tables are `lake.<schema>.<table>`.
- `fixtures.scenario.prepare(name)` delivers the synthetic data, runs the pipeline on it, late corrections included, and
  returns the answer key. In staging, Dagster has already done that, so it only returns the key.
- `FACTORY_DB` names the DuckDB file. Point it somewhere new to start from nothing.
