"""Dagster definitions: one daily-partitioned asset that builds the dbt project for its day."""
from dagster import (AssetExecutionContext, DailyPartitionsDefinition, DefaultScheduleStatus, Definitions, asset,
                     build_schedule_from_partitioned_job, define_asset_job)
from factory_runtime.run import run_partition

daily = DailyPartitionsDefinition(start_date="2026-01-01")


@asset(partitions_def=daily)
def claims_enrichment(context: AssetExecutionContext) -> None:
    run_partition("claims_enrichment", context.partition_key)


job = define_asset_job("claims_enrichment_job", selection=[claims_enrichment])
schedule = build_schedule_from_partitioned_job(job, default_status=DefaultScheduleStatus.RUNNING)

defs = Definitions(assets=[claims_enrichment], jobs=[job], schedules=[schedule])
