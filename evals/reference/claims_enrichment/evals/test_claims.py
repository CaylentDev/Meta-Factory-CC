"""Acceptance tests for the claims enrichment spec, as a Test Author might write them."""
import os
from datetime import date

import pytest
from factory_runtime import lake
from factory_runtime.run import run_partition
from fixtures import scenario

NAME, MART, QUARANTINE = "claims_enrichment", "lake.marts.claims_enriched", "lake.marts.claims_quarantine"


def one(sql):
    return list(lake.rows(sql)[0].values())[0]


def everything():
    return [lake.rows(f"select * from {t} order by all") for t in (MART, QUARANTINE)]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    os.environ["FACTORY_DB"] = str(tmp_path_factory.mktemp("lake") / "lake.db")
    try:
        return scenario.prepare(NAME), None
    except Exception as exc:  # reported by the tests, so that each one runs and fails while nothing is built
        return None, f"{type(exc).__name__}: {exc}"


@pytest.fixture
def key(built):
    return built[0]


def ready(built):
    assert built[1] is None, built[1]


def test_ac01_each_valid_claim_appears_once(built, key):
    ready(built)
    assert (one(f"select count(*) from {MART}"), one(f"select count(distinct claim_id) from {MART}")) == (key["valid_claims"],) * 2
    days = lake.rows(f"select service_date::varchar as d, count(*) as n from {MART} group by 1")
    assert {r["d"]: r["n"] for r in days} == key["claims_per_day"]


def test_ac02_invalid_claims_are_quarantined_with_a_reason(built, key):
    ready(built)
    assert {r["reason"]: r["n"] for r in lake.rows(f"select reason, count(*) as n from {QUARANTINE} group by 1")} == key["quarantined"]


def test_ac03_unknown_provider_keeps_a_null_specialty(built, key):
    ready(built)
    assert one(f"select count(provider_specialty) from {MART}") == key["matched_claims"] < key["valid_claims"]


def test_ac04_claim_age(built):
    ready(built)
    assert one(f"select count(*) from {MART} where claim_age_days <> submitted_date - service_date or claim_age_days < 0 or claim_age_days is null") == 0


def test_ac05_high_cost(built, key):
    ready(built)
    assert one(f"select count(*) from {MART} where is_high_cost") == key["high_cost_claims"]
    assert one(f"select count(*) from {MART} where is_high_cost <> (billed_amount >= 10000.00)") == 0


def test_ac06_no_identifier_reaches_an_output(built, key):
    ready(built)
    for table in (MART, QUARANTINE):
        assert one(f"select count(*) from {table} t where contains(t::varchar, '{key['marker']}')") == 0
        assert not {"member_name", "ssn", "date_of_birth", "member_id"} & set(lake.rows(f"select * from {table} limit 1")[0])
    assert one(f"select min(length(member_key)) from {MART}") == 64


def test_ac07_rerun_changes_nothing(built):
    ready(built)
    before = everything()
    for day in ("2026-01-05", "2026-01-08"):
        run_partition(NAME, day)
    assert everything() == before


def test_ac08_a_later_version_wins(built, key):
    ready(built)
    assert one(f"select (sum(billed_amount) * 100)::bigint from {MART}") == key["billed_cents"]
    victim = lake.rows(f"select claim_id, billed_amount from {MART} where service_date = date '2026-01-06' order by claim_id limit 1")[0]
    old = lake.rows(f"select * from lake.raw.claims where claim_id = '{victim['claim_id']}' limit 1")[0]
    row = {k: str(v) for k, v in old.items()}
    scenario.load([dict(row, billed_amount="1234.56", submitted_date="2026-03-01")])
    run_partition(NAME, "2026-01-06")
    scenario.load([dict(row, billed_amount="9.99", submitted_date=str(date(2026, 1, 6)))])  # an older version that turns up last
    run_partition(NAME, "2026-01-06")
    assert [float(r["billed_amount"]) for r in lake.rows(f"select billed_amount from {MART} where claim_id = '{victim['claim_id']}'")] == [1234.56]
