"""Run a pipeline's dbt project for one daily partition, and report what happened.

    python -m factory_runtime.run --pipeline claims_enrichment --partition 2026-01-05
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from factory_runtime import telemetry

PROFILES = Path(__file__).with_name("profiles")


class PipelineFailed(RuntimeError):
    pass


def project(pipeline: str) -> Path:
    """The dbt project. FACTORY_PIPELINES overrides where pipelines live."""
    if not pipeline.replace("_", "").isalnum():
        raise ValueError(f"bad pipeline name {pipeline!r}")
    return Path(os.environ.get("FACTORY_PIPELINES", "pipelines"), pipeline, "dbt").resolve(strict=True)


def run_partition(pipeline: str, partition: str) -> dict:
    """Build every model for one day. Raises PipelineFailed if any model or dbt test fails."""
    date.fromisoformat(partition)
    with tempfile.TemporaryDirectory(prefix="dbt-") as scratch, telemetry.run(pipeline, partition) as report:
        command = [shutil.which("dbt", path=f"{Path(sys.executable).parent}:{os.environ.get('PATH', '')}") or "dbt", "build",
                   "--project-dir", str(project(pipeline)), "--profiles-dir", str(PROFILES), "--profile", "factory",
                   "--target-path", f"{scratch}/target", "--log-path", f"{scratch}/logs", "--no-partial-parse",
                   "--vars", json.dumps({"partition_date": partition})]
        run = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"})
        results = Path(scratch, "target/run_results.json")
        nodes = [{"node": r["unique_id"], "status": str(r["status"]), "seconds": round(r["execution_time"], 3)}
                 for r in json.loads(results.read_text())["results"]] if results.exists() else []
        manifest = Path(scratch, "target/manifest.json")
        if manifest.exists():
            report.lineage(json.loads(manifest.read_text()))
        report.nodes = nodes
        if run.returncode or not nodes:
            # dbt prints compiled SQL and row values on some failures, so only names and states leave this process.
            bad = [n["node"] for n in nodes if n["status"] not in ("success", "pass")]
            raise PipelineFailed(f"dbt exit code {run.returncode}; failed: {', '.join(bad) or 'before any model ran'}{_reason(run.stdout) if not nodes else ''}")
    return {"pipeline": pipeline, "partition": partition, "nodes": nodes}


def _reason(output: str) -> str:
    return "\n" + "\n".join(output.splitlines()[-25:])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pipeline", required=True)
    ap.add_argument("--partition", required=True)
    args = ap.parse_args()
    print(json.dumps(run_partition(args.pipeline, args.partition)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
