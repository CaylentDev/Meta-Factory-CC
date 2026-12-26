"""Dagster definitions: one asset, one partition a day."""
import dagster as dg
from factory_runtime.run import run_partition

DAILY = dg.DailyPartitionsDefinition(start_date="2026-01-01")


@dg.asset(partitions_def=DAILY, group_name="claims")
def claims_enrichment(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    result = run_partition("claims_enrichment", context.partition_key)
    return dg.MaterializeResult(metadata={"nodes": len(result["nodes"])})


defs = dg.Definitions(
    assets=[claims_enrichment],
    schedules=[dg.build_schedule_from_partitioned_job(dg.define_asset_job("claims_daily", [claims_enrichment], partitions_def=DAILY), hour_of_day=2)],
)
