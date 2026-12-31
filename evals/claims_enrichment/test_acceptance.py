"""Acceptance tests for changes/0002-claims-enrichment.

Every test starts from its own DuckDB file. Sensitive values are only ever taken from the fixtures while the code runs, and
assertions about them compare counts or flags so that a failure does not print them.
"""
import hashlib
import hmac
import importlib.util
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "infra" / "runtime"
for _path in (str(RUNTIME), str(ROOT)):
    if _path not in sys.path:
        sys.path.append(_path)

from factory_runtime import lake  # noqa: E402
from factory_runtime.run import PROFILES, project, run_partition  # noqa: E402

from fixtures import scenario  # noqa: E402
from fixtures.generate import MARKER, generate  # noqa: E402

PIPELINE = "claims_enrichment"
HASH_KEY = "acceptance-test-hash-key-0002"
MART = "lake.marts.claims_enriched"
QUARANTINE = "lake.marts.claims_quarantine"
FORBIDDEN_COLUMNS = {"member_name", "ssn", "date_of_birth", "member_id"}
_SCENARIO: dict = {}


# --- environment -----------------------------------------------------------------------------------------------------

def use_db(monkeypatch, path, hash_key=HASH_KEY):
    monkeypatch.setenv("FACTORY_TARGET", "local")
    monkeypatch.setenv("FACTORY_DB", str(path))
    monkeypatch.setenv("FACTORY_HASH_KEY", hash_key)
    monkeypatch.delenv("FACTORY_COLLECTOR", raising=False)
    monkeypatch.setenv("FACTORY_PIPELINES", os.environ.get("FACTORY_PIPELINES") or str(ROOT / "pipelines"))
    paths = [str(RUNTIME), str(ROOT), *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(dict.fromkeys(paths)))


def prepared(monkeypatch, tmp_path) -> dict:
    """A private copy of the database after the whole synthetic scenario has run. Returns the answer key."""
    if not _SCENARIO:
        source = Path(tempfile.mkdtemp(prefix="claims-scenario-")) / "scenario.duckdb"
        use_db(monkeypatch, source)
        try:
            _SCENARIO.update(db=source, key=scenario.prepare(PIPELINE))
        except Exception as error:
            _SCENARIO.update(error=f"the pipeline did not run on the synthetic scenario: {type(error).__name__}: {error}")
    assert "error" not in _SCENARIO, _SCENARIO.get("error")
    copy = tmp_path / "scenario.duckdb"
    shutil.copy(_SCENARIO["db"], copy)
    use_db(monkeypatch, copy)
    return _SCENARIO["key"]


def fresh(monkeypatch, path, hash_key=HASH_KEY):
    """A new database that holds only the two reference tables."""
    use_db(monkeypatch, path, hash_key)
    _, providers, diagnoses, _ = source()
    scenario.load(providers=providers, diagnosis_codes=diagnoses)


def run_days(days):
    for day in days:
        run_partition(PIPELINE, day)


def deliver(rows):
    """Append raw claims and run the partitions they belong to."""
    scenario.load(rows)
    run_days(scenario.partitions(rows))


# --- synthetic data --------------------------------------------------------------------------------------------------

@lru_cache(maxsize=None)
def source():
    return generate(scenario.SEED, scenario.START, scenario.DAYS)


def claim(claim_id, service="2026-01-05", submitted="2026-01-07", amount="125.00", who=0, **changes) -> dict:
    """A hand-made raw claim. The member fields come from a fixture row."""
    claims, providers, diagnoses, _ = source()
    members = list({c["member_id"]: c for c in sorted(claims, key=lambda c: c["member_id"])}.values())
    row = dict(members[who], claim_id=claim_id, service_date=service, submitted_date=submitted, billed_amount=amount,
               provider_id=providers[0]["provider_id"], diagnosis_code=diagnoses[0]["diagnosis_code"])
    row.update(changes)
    return row


def is_invalid(row) -> bool:
    known = {d["diagnosis_code"] for d in source()[2]}
    return (not row["claim_id"] or not row["service_date"] or not row["billed_amount"] or Decimal(row["billed_amount"]) <= 0
            or row["submitted_date"] < row["service_date"] or row["diagnosis_code"] not in known)


def expected_mart() -> dict:
    """claim_id -> the latest valid raw row of the scenario."""
    latest: dict = {}
    for row in source()[0]:
        if not is_invalid(row):
            held = latest.get(row["claim_id"])
            if held is None or row["submitted_date"] > held["submitted_date"]:
                latest[row["claim_id"]] = row
    return latest


def expected_quarantine() -> list:
    """The distinct invalid raw rows of the scenario."""
    return list({tuple(sorted(r.items())): r for r in source()[0] if is_invalid(r)}.values())


def keyed(text: str) -> str:
    return hmac.new(HASH_KEY.encode(), text.encode(), hashlib.sha256).hexdigest()


# --- reading ---------------------------------------------------------------------------------------------------------

def mart() -> list[dict]:
    return lake.rows(f"select * from {MART}")


def quarantine() -> list[dict]:
    return lake.rows(f"select * from {QUARANTINE}")


def by_claim() -> dict:
    found = mart()
    assert len({r["claim_id"] for r in found}) == len(found), "a claim_id appears more than once in the mart"
    return {r["claim_id"]: r for r in found}


def snapshot():
    order = lambda rows: sorted((tuple(sorted((k, str(v)) for k, v in r.items())) for r in rows))  # noqa: E731
    return order(mart()), order(quarantine())


def check_contract(table, contract_name):
    contract = yaml.safe_load((ROOT / "contracts" / contract_name).read_text())
    schema, name = table.split(".")[1:]
    found = {r["column_name"]: r["data_type"].upper() for r in lake.rows(
        f"select column_name, data_type from information_schema.columns "
        f"where table_catalog = 'lake' and table_schema = '{schema}' and table_name = '{name}'")}
    assert sorted(found) == sorted(c["name"] for c in contract["columns"])
    integers = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT"}
    rows = lake.rows(f"select * from {table}")
    assert rows, f"{table} is empty"
    for column in contract["columns"]:
        actual, wanted = found[column["name"]].replace(" ", ""), column["type"].upper()
        if wanted == "INTEGER":
            assert actual in integers, f"{column['name']} is {actual}"
        else:
            assert actual == wanted, f"{column['name']} is {actual}, not {wanted}"
        if not column["nullable"]:
            assert sum(r[column["name"]] is None for r in rows) == 0, f"{column['name']} has nulls"


# --- forbidden values ------------------------------------------------------------------------------------------------

def forbidden_found(text: str) -> int:
    """How many kinds of sensitive or free-text value the text holds."""
    claims = source()[0]
    upper = text.upper()
    found = int(MARKER.upper() in upper)  # every member_id and member_name carries it
    found += len({c["ssn"] for c in claims} & set(re.findall(r"(?=(\d{3}-\d{2}-\d{4}))", text)))
    found += len({c["date_of_birth"] for c in claims} & set(re.findall(r"(?=(\d{4}-\d{2}-\d{2}))", text)))
    found += int("SYNTHETIC CLINIC" in upper)  # every provider_name starts so
    return found


def written_tables() -> list[str]:
    """Every table and view in the lake outside raw: whatever the pipeline wrote."""
    return [f'lake."{r["table_schema"]}"."{r["table_name"]}"' for r in lake.rows(
        "select table_schema, table_name from information_schema.tables where table_catalog = 'lake' and table_schema <> 'raw'")]


# --- AC-01 -----------------------------------------------------------------------------------------------------------

def test_ac01_every_valid_claim_appears_exactly_once(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    found = mart()
    assert len(found) == key["valid_claims"]
    assert Counter(r["claim_id"] for r in found) == Counter(expected_mart().keys())
    assert dict(Counter(r["service_date"].isoformat() for r in found)) == key["claims_per_day"]


def test_ac01_rows_carry_the_claim_and_its_diagnosis_category(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    category = {d["diagnosis_code"]: d["category"] for d in source()[2]}
    found, expected = by_claim(), expected_mart()
    assert set(found) == set(expected)
    wrong = [i for i, raw in expected.items() if (
        found[i]["provider_id"], found[i]["diagnosis_code"], found[i]["diagnosis_category"],
        found[i]["service_date"].isoformat(), found[i]["submitted_date"].isoformat(), found[i]["billed_amount"]
    ) != (raw["provider_id"], raw["diagnosis_code"], category[raw["diagnosis_code"]],
          raw["service_date"], raw["submitted_date"], Decimal(raw["billed_amount"]))]
    assert not wrong, f"{len(wrong)} claims differ from raw, for example {wrong[:5]}"
    assert sum(int(r["billed_amount"] * 100) for r in found.values()) == key["billed_cents"]


def test_ac01_mart_matches_its_contract(monkeypatch, tmp_path):
    prepared(monkeypatch, tmp_path)
    check_contract(MART, "claims_enriched.yaml")


def test_ac01_the_same_delivery_twice_gives_one_row(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    row = claim("T0101")
    deliver([row, dict(row)])
    deliver([dict(row)])
    assert [r["claim_id"] for r in mart()] == ["T0101"]


# --- AC-02 -----------------------------------------------------------------------------------------------------------

def test_ac02_invalid_claims_are_quarantined_and_kept_out_of_the_mart(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    found, expected = quarantine(), expected_quarantine()
    assert len(found) == sum(key["quarantined"].values()) == len(expected)
    assert Counter((r["claim_id"], r["service_date"].isoformat()) for r in found) == \
        Counter((r["claim_id"] or None, r["service_date"] or r["submitted_date"]) for r in expected)
    assert all(r["reason"] and r["reason"].strip() for r in found)
    assert all(r["row_key"] for r in found)
    assert len({r["row_key"] for r in found}) == len(found)
    in_mart = {r["claim_id"] for r in mart()}
    assert in_mart and not in_mart & {r["claim_id"] for r in expected}


def test_ac02_each_rule_at_its_edge(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    invalid = [
        claim("", who=1),
        claim("T0202", service="", submitted="2026-01-09"),
        claim("T0203", amount=""),
        claim("T0204", amount="0.00"),
        claim("T0205", amount="-0.01"),
        claim("T0206", service="2026-01-05", submitted="2026-01-04"),
        claim("T0207", diagnosis_code="SYN999"),
    ]
    valid = [claim("T0208", amount="0.01"), claim("T0209", submitted="2026-01-05")]
    deliver(invalid + valid)
    assert sorted(r["claim_id"] for r in mart()) == ["T0208", "T0209"]
    found = quarantine()
    assert Counter(r["claim_id"] for r in found) == Counter([None, "T0202", "T0203", "T0204", "T0205", "T0206", "T0207"])
    assert all(r["reason"] and r["reason"].strip() for r in found)
    dates = {r["claim_id"]: r["service_date"].isoformat() for r in found}
    assert dates["T0202"] == "2026-01-09", "a row with no service_date belongs to its submitted_date partition"
    assert dates["T0203"] == "2026-01-05"


def test_ac02_row_key_is_one_per_distinct_raw_row(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    first, second = claim("", amount="10.00"), claim("", amount="11.00")
    deliver([first, dict(first), second])
    deliver([dict(first)])
    found = quarantine()
    assert len(found) == 2
    assert len({r["row_key"] for r in found if r["row_key"]}) == 2


def test_ac02_row_key_depends_on_the_secret_key(monkeypatch, tmp_path):
    keys = []
    for name, secret in (("a", HASH_KEY), ("b", HASH_KEY + "-other")):
        fresh(monkeypatch, tmp_path / f"{name}.duckdb", secret)
        deliver([claim("T0211", amount="0.00")])
        keys.append([r["row_key"] for r in quarantine()])
    assert len(keys[0]) == len(keys[1]) == 1
    assert keys[0] != keys[1]


def test_ac02_quarantine_matches_its_contract(monkeypatch, tmp_path):
    prepared(monkeypatch, tmp_path)
    check_contract(QUARANTINE, "claims_quarantine.yaml")


# --- AC-03 -----------------------------------------------------------------------------------------------------------

def test_ac03_specialty_and_state_come_from_providers(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    providers = {p["provider_id"]: p for p in source()[1]}
    found = mart()
    assert len(found) == key["valid_claims"]
    matched = [r for r in found if r["provider_id"] in providers]
    unmatched = [r for r in found if r["provider_id"] not in providers]
    assert len(matched) == key["matched_claims"] and unmatched
    assert all(r["provider_specialty"] == providers[r["provider_id"]]["specialty"] for r in matched)
    assert all(r["provider_state"] == providers[r["provider_id"]]["state"] for r in matched)
    assert all(r["provider_specialty"] is None for r in unmatched)


def test_ac03_a_claim_with_an_unknown_provider_stays_in_the_mart(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    deliver([claim("T0301", provider_id="P9999"), claim("T0302")])
    found = by_claim()
    assert set(found) == {"T0301", "T0302"}
    assert found["T0301"]["provider_specialty"] is None
    assert found["T0302"]["provider_specialty"] == source()[1][0]["specialty"]
    assert quarantine() == []


# --- AC-04 -----------------------------------------------------------------------------------------------------------

def test_ac04_claim_age_days_over_the_scenario(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    found = mart()
    assert len(found) == key["valid_claims"]
    assert all(r["claim_age_days"] == (r["submitted_date"] - r["service_date"]).days for r in found)
    assert all(r["claim_age_days"] >= 0 for r in found)


def test_ac04_claim_age_days_at_the_edges(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    deliver([claim("T0401", submitted="2026-01-05"), claim("T0402", submitted="2026-01-06"),
             claim("T0403", service="2026-01-30", submitted="2026-03-02"), claim("T0404", submitted="2026-01-04")])
    ages = {i: r["claim_age_days"] for i, r in by_claim().items()}
    assert ages == {"T0401": 0, "T0402": 1, "T0403": (date(2026, 3, 2) - date(2026, 1, 30)).days}


# --- AC-05 -----------------------------------------------------------------------------------------------------------

def test_ac05_high_cost_starts_at_exactly_ten_thousand(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    deliver([claim("T0501", amount="9999.99"), claim("T0502", amount="10000.00"), claim("T0503", amount="10000.01")])
    assert {i: r["is_high_cost"] for i, r in by_claim().items()} == {"T0501": False, "T0502": True, "T0503": True}


def test_ac05_high_cost_over_the_scenario(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    found = mart()
    assert len(found) == key["valid_claims"]
    assert all(r["is_high_cost"] is (r["billed_amount"] >= Decimal("10000.00")) for r in found)
    assert sum(r["is_high_cost"] is True for r in found) == key["high_cost_claims"]


# --- AC-06 -----------------------------------------------------------------------------------------------------------

def test_ac06_member_key_is_the_keyed_hash_of_member_id(monkeypatch, tmp_path):
    prepared(monkeypatch, tmp_path)
    found, expected = by_claim(), expected_mart()
    assert set(found) == set(expected)
    wrong = sum(found[i]["member_key"] != keyed(raw["member_id"]) for i, raw in expected.items())
    assert wrong == 0, f"{wrong} rows do not hold keyed_hash(member_id)"


def test_ac06_no_identifier_or_name_is_written_to_the_lake(monkeypatch, tmp_path):
    prepared(monkeypatch, tmp_path)
    tables = written_tables()
    assert mart() and quarantine()
    for table in tables:
        found = lake.rows(f"select * from {table}")
        columns = {r["column_name"].lower() for r in lake.rows(f"describe {table}")}
        assert not columns & FORBIDDEN_COLUMNS, f"{table} has forbidden columns {sorted(columns & FORBIDDEN_COLUMNS)}"
        text = "\n".join(repr(str(v)) for r in found for v in r.values()) + "\n"
        count = forbidden_found(text)
        assert count == 0, f"{table} holds forbidden values"


def test_ac06_no_identifier_or_name_reaches_the_dbt_log(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    day = scenario.START.isoformat()
    scenario.load([r for r in scenario.deliveries()[0] if (r["service_date"] or r["submitted_date"]) == day])
    logs = tmp_path / "logs"
    command = [shutil.which("dbt", path=f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}") or "dbt", "build",
               "--project-dir", str(project(PIPELINE)), "--profiles-dir", str(PROFILES), "--profile", "factory",
               "--target-path", str(tmp_path / "target"), "--log-path", str(logs), "--no-partial-parse",
               "--vars", f'{{"partition_date": "{day}"}}']
    done = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"})
    assert done.returncode == 0, "dbt build failed"
    assert mart(), "the run published nothing"
    text = done.stdout + done.stderr + "".join(p.read_text(errors="replace") for p in logs.rglob("*") if p.is_file())
    count = forbidden_found(text)
    assert count == 0, "the dbt output or log holds a forbidden value"


def test_ac06_no_identifier_or_name_reaches_the_dagster_log(monkeypatch, tmp_path, capfd, caplog):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    day = scenario.START.isoformat()
    scenario.load([r for r in scenario.deliveries()[0] if (r["service_date"] or r["submitted_date"]) == day])
    caplog.set_level(logging.DEBUG)
    result = dagster_run(day)
    assert result.success
    assert mart(), "the run published nothing"
    events = "\n".join(str(e) for e in result.all_events)
    out = capfd.readouterr()
    count = forbidden_found("\n".join((out.out, out.err, caplog.text, events)))
    assert count == 0, "the Dagster output or log holds a forbidden value"


# --- AC-07 -----------------------------------------------------------------------------------------------------------

def definitions():
    path = Path(os.environ["FACTORY_PIPELINES"]) / PIPELINE / "definitions.py"
    assert path.is_file(), f"{path} does not exist"
    spec = importlib.util.spec_from_file_location("claims_enrichment_definitions", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.defs


def dagster_run(day):
    return definitions().resolve_implicit_global_asset_job_def().execute_in_process(partition_key=day)


def test_ac07_running_partitions_again_changes_nothing(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    before = snapshot()
    assert len(before[0]) == key["valid_claims"] and before[1]
    on_time, late, *_ = scenario.deliveries()
    without_service_date = [r["submitted_date"] for r in on_time if not r["service_date"]]
    days = scenario.partitions(on_time)[:2] + scenario.partitions(late)[:2] + without_service_date[:1]
    run_days(days + days[::-1])
    assert snapshot() == before


def test_ac07_a_backfill_from_nothing_in_reverse_order_gives_the_same_rows(monkeypatch, tmp_path):
    key = prepared(monkeypatch, tmp_path)
    incremental = snapshot()
    assert len(incremental[0]) == key["valid_claims"] and incremental[1]
    fresh(monkeypatch, tmp_path / "backfill.duckdb")
    claims = source()[0]
    scenario.load(claims)
    run_days(scenario.partitions(claims)[::-1])
    assert snapshot() == incremental


def test_ac07_the_daily_asset_can_backfill_from_the_first_partition(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    graph = definitions().resolve_asset_graph()
    partitions = [graph.get(k).partitions_def for k in graph.get_all_asset_keys()]
    daily = [p for p in partitions if p is not None]
    assert daily, "no partitioned asset"
    assert all("2026-01-01" in p.get_partition_keys() for p in daily)
    assert all("2026-01-02" in p.get_partition_keys() for p in daily)
    scenario.load([claim("T0701", service="2026-01-01", submitted="2026-01-03"), claim("T0702", service="2026-01-01", amount="0.00")])
    assert dagster_run("2026-01-01").success
    before = snapshot()
    assert len(before[0]) == 1 and len(before[1]) == 1
    assert dagster_run("2026-01-01").success
    assert snapshot() == before


def test_ac07_versions_with_the_same_submitted_date_always_resolve_the_same_way(monkeypatch, tmp_path):
    ids = [f"T07{n:02d}" for n in range(10, 30)]
    one = [claim(i, amount=f"{100 + n}.00") for n, i in enumerate(ids)]
    two = [claim(i, amount=f"{900 - n}.00") for n, i in enumerate(ids)]

    def winners():
        return {i: r["billed_amount"] for i, r in by_claim().items()}

    fresh(monkeypatch, tmp_path / "a.duckdb")
    deliver(one + two)
    first = winners()
    assert set(first) == set(ids)
    run_days(["2026-01-05"])
    assert winners() == first

    fresh(monkeypatch, tmp_path / "b.duckdb")
    deliver((one + two)[::-1])
    assert winners() == first

    fresh(monkeypatch, tmp_path / "c.duckdb")
    deliver(two)
    deliver(one)
    assert winners() == first


# --- AC-08 -----------------------------------------------------------------------------------------------------------

def test_ac08_late_corrections_win_over_the_scenario(monkeypatch, tmp_path):
    prepared(monkeypatch, tmp_path)
    late = scenario.deliveries()[1]
    corrected = {r["claim_id"] for r in late if not is_invalid(r)}
    assert corrected
    found, expected = by_claim(), expected_mart()
    assert corrected <= set(found)
    assert all(found[i]["billed_amount"] == Decimal(expected[i]["billed_amount"]) for i in corrected)
    assert all(found[i]["submitted_date"].isoformat() == expected[i]["submitted_date"] for i in corrected)


def test_ac08_a_correction_replaces_the_whole_earlier_version(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    _, providers, diagnoses, _ = source()
    deliver([claim("T0801", amount="500.00"), claim("T0802")])
    deliver([claim("T0801", submitted="2026-01-25", amount="12000.00", provider_id=providers[1]["provider_id"],
                   diagnosis_code=diagnoses[1]["diagnosis_code"])])
    found = by_claim()
    assert set(found) == {"T0801", "T0802"}
    row = found["T0801"]
    assert (row["billed_amount"], row["is_high_cost"], row["claim_age_days"]) == (Decimal("12000.00"), True, 20)
    assert (row["provider_id"], row["provider_specialty"], row["provider_state"]) == \
        (providers[1]["provider_id"], providers[1]["specialty"], providers[1]["state"])
    assert (row["diagnosis_code"], row["diagnosis_category"]) == (diagnoses[1]["diagnosis_code"], diagnoses[1]["category"])


def test_ac08_an_older_version_that_arrives_late_does_not_win(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    deliver([claim("T0803", submitted="2026-01-20", amount="300.00")])
    deliver([claim("T0803", submitted="2026-01-08", amount="200.00")])
    assert [(r["claim_id"], r["billed_amount"]) for r in mart()] == [("T0803", Decimal("300.00"))]


def test_ac08_an_invalid_correction_leaves_the_latest_valid_version(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    deliver([claim("T0804", submitted="2026-01-07", amount="100.00")])
    deliver([claim("T0804", submitted="2026-01-10", amount="200.00")])
    deliver([claim("T0804", submitted="2026-01-15", amount="0.00")])
    deliver([claim("T0804", service="", submitted="2026-01-18", amount="400.00")])
    run_days(["2026-01-05"])
    assert [(r["claim_id"], r["billed_amount"]) for r in mart()] == [("T0804", Decimal("200.00"))]
    assert sorted((r["claim_id"], r["service_date"].isoformat()) for r in quarantine()) == \
        [("T0804", "2026-01-05"), ("T0804", "2026-01-18")]


def test_ac08_a_correction_to_the_service_date_leaves_one_row(monkeypatch, tmp_path):
    fresh(monkeypatch, tmp_path / "t.duckdb")
    deliver([claim("T0805", service="2026-01-05", submitted="2026-01-07")])
    deliver([claim("T0805", service="2026-01-06", submitted="2026-01-12")])
    run_days(["2026-01-05", "2026-01-06"])
    assert [(r["claim_id"], r["service_date"].isoformat()) for r in mart()] == [("T0805", "2026-01-06")]
