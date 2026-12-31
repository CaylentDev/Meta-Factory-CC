"""A run for one day also publishes what arrived for other days and is not yet in the outputs.

Member fields are taken from the fixtures while the test runs.
"""
import os
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "infra" / "runtime"
for _path in (str(RUNTIME), str(ROOT)):
    if _path not in sys.path:
        sys.path.append(_path)

from factory_runtime import lake  # noqa: E402
from factory_runtime.run import run_partition  # noqa: E402

from fixtures import scenario  # noqa: E402

OTHER_DAY = "2026-02-20"


def test_a_run_for_another_day_publishes_late_rows_and_corrections(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_TARGET", "local")
    monkeypatch.setenv("FACTORY_DB", str(tmp_path / "catch_up.duckdb"))
    monkeypatch.setenv("FACTORY_HASH_KEY", "unit-test-hash-key-0002")
    monkeypatch.setenv("FACTORY_PIPELINES", str(ROOT / "pipelines"))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(RUNTIME), str(ROOT), os.environ.get("PYTHONPATH")])))
    monkeypatch.delenv("FACTORY_COLLECTOR", raising=False)

    claims, providers, diagnoses, _ = scenario.generate(scenario.SEED, scenario.START, scenario.DAYS)
    base = dict(claims[0], provider_id=providers[0]["provider_id"], diagnosis_code=diagnoses[0]["diagnosis_code"],
                service_date="2026-01-05", submitted_date="2026-01-07", billed_amount="100.00")
    scenario.load(providers=providers, diagnosis_codes=diagnoses)
    scenario.load([dict(base, claim_id="U0001")])
    run_partition("claims_enrichment", OTHER_DAY)  # creates the outputs

    # Delivered after the outputs exist, none of it for the day that runs next.
    scenario.load([dict(base, claim_id="U0001", submitted_date="2026-01-12", billed_amount="200.00"),
                   dict(base, claim_id="U0002", service_date="2026-01-06"),
                   dict(base, claim_id="U0003", billed_amount="0.00")])
    run_partition("claims_enrichment", OTHER_DAY)

    mart = lake.rows("select claim_id, billed_amount from lake.marts.claims_enriched order by claim_id")
    assert [(r["claim_id"], r["billed_amount"]) for r in mart] == [("U0001", Decimal("200.00")), ("U0002", Decimal("100.00"))]
    held = lake.rows("select claim_id from lake.marts.claims_quarantine")
    assert [r["claim_id"] for r in held] == ["U0003"]
