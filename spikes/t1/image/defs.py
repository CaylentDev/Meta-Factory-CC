import os
import subprocess

import dagster as dg

DAILY = dg.DailyPartitionsDefinition(start_date="2026-01-01", end_date="2026-01-06")


@dg.asset(partitions_def=DAILY)
def enriched(context):
    run = subprocess.run(["dbt", "run", "--project-dir", "/app/dbt", "--profiles-dir", "/app/dbt", "--target-path", "/tmp/target",
                          "--log-path", "/tmp/logs", "--vars", f"{{v: {int(os.environ.get('V', '1'))}}}"], capture_output=True, text=True)
    context.log.info(run.stdout[-2000:])
    assert run.returncode == 0, run.stdout[-2000:]


defs = dg.Definitions(assets=[enriched])
