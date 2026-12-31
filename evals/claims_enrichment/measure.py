"""Measure the spec's evals. ``python evals/claims_enrichment/measure.py --out FILE``."""
import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _path in (str(ROOT / "infra" / "runtime"), str(ROOT)):
    if _path not in sys.path:
        sys.path.append(_path)

from factory_runtime import lake  # noqa: E402

from fixtures import scenario  # noqa: E402

TABLES = ("lake.marts.claims_enriched", "lake.marts.claims_quarantine")


def offline_defaults():
    """Fill in only what a local run lacks. Staging brings its own environment."""
    if lake.target() != "local":
        return
    os.environ.setdefault("FACTORY_DB", str(Path(tempfile.mkdtemp(prefix="claims-measure-")) / "measure.duckdb"))
    os.environ.setdefault("FACTORY_HASH_KEY", "acceptance-test-hash-key-0002")
    os.environ.setdefault("FACTORY_PIPELINES", str(ROOT / "pipelines"))
    paths = [str(ROOT / "infra" / "runtime"), str(ROOT), *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]
    os.environ["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))


def forbidden_values_found(tables: dict) -> int:
    """Forbidden columns, plus cells that hold a member identifier, name, social security number or birth date."""
    on_time, late, *_ = scenario.deliveries()
    claims = on_time + late
    exact = {c[f] for c in claims for f in ("member_id", "member_name", "ssn", "date_of_birth")}
    marker = scenario.generate(scenario.SEED, scenario.START, scenario.DAYS)[3]["marker"]
    shaped = re.compile(r"(?=(\d{3}-\d{2}-\d{4}|\d{4}-\d{2}-\d{2}))")
    count = 0
    for rows in tables.values():
        if rows:
            count += len({"member_name", "ssn", "date_of_birth", "member_id"} & {c.lower() for c in rows[0]})
        for row in rows:
            for value in row.values():
                text = str(value)
                count += marker in text or any(token in exact for token in shaped.findall(text))
    return count


def measure() -> dict:
    offline_defaults()
    key = scenario.prepare("claims_enrichment")
    tables = {name: lake.rows(f"select * from {name}") for name in TABLES}
    mart = tables[TABLES[0]]
    matched = sum(r["provider_specialty"] is not None for r in mart)
    return {
        "provider_match_rate": matched / key["valid_claims"],
        "row_reconciliation": abs(key["valid_claims"] - len(mart)),
        "pii_leaks": forbidden_values_found(tables),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.write_text(json.dumps(measure(), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
