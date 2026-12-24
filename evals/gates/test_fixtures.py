"""AC-17, generator half: repeatable, clearly synthetic, and containing every case the pipeline must handle."""
import csv
import re
from collections import Counter
from datetime import date

import pytest
from conftest import ROOT  # noqa: F401  (puts the repository on sys.path)

from fixtures import generate as g
from fixtures.calendar import Calendar

START = date(2026, 1, 5)


@pytest.fixture(scope="module")
def data():
    return g.generate(7, START, 28)


def test_same_seed_gives_identical_files(tmp_path):
    g.write(tmp_path / "a", 7, START, 5)
    g.write(tmp_path / "b", 7, START, 5)
    g.write(tmp_path / "c", 8, START, 5)
    read = lambda d: {p.name: p.read_bytes() for p in (tmp_path / d).iterdir()}
    assert len(read("a")) == 4 and read("a") == read("b")
    assert read("a")["claims.csv"] != read("c")["claims.csv"]


def test_identities_cannot_be_real(data):
    for c in data[0]:
        assert re.fullmatch(r"9\d\d-\d\d-\d{4}", c["ssn"])
        assert c["member_id"].startswith(g.MARKER) and c["member_name"].startswith(g.MARKER)


def test_every_hard_case_is_present(data):
    claims, _, _, key = data
    assert set(key["quarantined"]) == set(g.BREAKS)
    assert key["matched_claims"] < key["valid_claims"]
    versions = Counter(c["claim_id"] for c in claims if c["claim_id"])
    assert max(versions.values()) == 2
    repeated = {i for i, n in versions.items() if n == 2}
    amounts = {i: {c["billed_amount"] for c in claims if c["claim_id"] == i} for i in repeated}
    assert {len(a) for a in amounts.values()} == {1, 2}, "needs both exact duplicates and corrections"


def test_answer_key_matches_an_independent_count(tmp_path):
    key = g.write(tmp_path, 7, START, 28)
    rows = lambda n: list(csv.DictReader(open(tmp_path / f"{n}.csv")))
    codes = {d["diagnosis_code"] for d in rows("diagnosis_codes")}
    known = {p["provider_id"] for p in rows("providers")}
    good, bad = {}, 0
    for c in rows("claims"):
        ok = (c["claim_id"] and c["service_date"] and c["billed_amount"] and float(c["billed_amount"]) > 0
              and c["submitted_date"] >= c["service_date"] and c["diagnosis_code"] in codes)
        if not ok:
            bad += 1
        elif c["claim_id"] not in good or c["submitted_date"] > good[c["claim_id"]]["submitted_date"]:
            good[c["claim_id"]] = c
    assert len(good) == key["valid_claims"] and bad == sum(key["quarantined"].values())
    assert sum(c["provider_id"] in known for c in good.values()) == key["matched_claims"]
    assert sum(float(c["billed_amount"]) >= 10000 for c in good.values()) == key["high_cost_claims"]
    assert sum(round(float(c["billed_amount"]) * 100) for c in good.values()) == key["billed_cents"]


def test_match_rate_supports_the_spec_threshold():
    for seed in range(20):
        key = g.generate(seed, START, 7)[3]
        assert key["matched_claims"] / key["valid_claims"] >= 0.98, f"seed {seed} cannot meet the eval"


def test_volume_follows_the_calendar(data):
    per_day = data[3]["claims_per_day"]
    assert per_day["2026-01-19"] < per_day["2026-01-12"] / 4, "a holiday Monday is quiet"
    assert per_day["2026-01-10"] < per_day["2026-01-08"] / 2, "a Saturday is quiet"


@pytest.mark.parametrize("day,kind", [
    ("2026-01-19", "holiday"), ("2026-07-03", "holiday"), ("2026-07-04", "weekend"), ("2026-01-30", "month_end"),
    ("2026-05-29", "month_end"), ("2027-12-30", "month_end"), ("2026-01-12", "monday"), ("2026-01-13", "normal"),
])
def test_day_types(day, kind):
    assert Calendar().day_type(date.fromisoformat(day)) == kind


def test_dates_outside_the_calendar_are_refused():
    with pytest.raises(ValueError, match="outside calendar"):
        Calendar().day_type(date(2028, 1, 3))
