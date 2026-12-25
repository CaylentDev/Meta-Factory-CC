"""AC-16: quiet on weekends and holidays, loud on a real fault, and never a flood of intents."""
import copy
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fixtures.calendar import Calendar  # noqa: E402
from fixtures.generate import VOLUME  # noqa: E402
from maintain import detect  # noqa: E402

CAL = Calendar()
BANDS = detect.load_bands()
START, TODAY = date(2026, 1, 2), date(2026, 12, 15)  # a Tuesday


def healthy(seed=1, end=date(2027, 3, 1)):
    rng, day, out = random.Random(seed), START, {m: {} for m in BANDS["metrics"]}
    while day < end:
        n = VOLUME[CAL.day_type(day)]
        out["rows_loaded"][day] = round(n * rng.gauss(1, 0.03))
        out["provider_match_rate"][day] = min(1.0, 0.992 + rng.gauss(0, 0.001))
        out["quarantine_rate"][day] = max(0.0, 0.03 + rng.gauss(0, 0.003))
        out["run_minutes"][day] = 6 + rng.gauss(0, 0.4)
        out["freshness_minutes"][day] = 25 + rng.gauss(0, 2)
        day += timedelta(days=1)
    return out


@pytest.fixture(scope="module")
def base():
    return healthy()


def at(history, day, metric, value):
    h = {m: dict(s) for m, s in history.items()}
    if value is None:
        del h[metric][day]
    else:
        h[metric][day] = value
    return {f.metric: f for f in detect.assess_day(h, day, BANDS, CAL)}[metric]


@pytest.mark.parametrize("seed", range(5))
def test_a_healthy_half_year_raises_no_incident(seed):
    history = healthy(seed)
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(180)]
    noisy = [f for d in days for f in detect.assess_day(history, d, BANDS, CAL) if f.breach]
    assert noisy == []


def test_the_same_volume_is_normal_on_a_holiday_and_a_breach_on_a_tuesday(base):
    holiday = date(2026, 12, 25)
    quiet = at(base, holiday, "rows_loaded", 30)
    assert (quiet.day_type, quiet.tier, quiet.cause) == ("holiday", "ok", "in_band")
    loud = at(base, TODAY, "rows_loaded", 30)
    assert (loud.day_type, loud.tier, loud.cause) == ("normal", "act", "low")


def test_a_monday_and_month_end_peak_is_normal_only_on_that_day(base):
    assert at(base, date(2026, 12, 14), "rows_loaded", 280).tier in ("ok", "log")
    assert at(base, date(2026, 11, 30), "rows_loaded", 320).tier in ("ok", "log")
    assert at(base, TODAY, "rows_loaded", 320).breach


def test_direction_is_respected(base):
    assert at(base, TODAY, "run_minutes", 1).tier == "ok", "a fast run is not a fault"
    assert at(base, TODAY, "run_minutes", 12).breach


def test_missing_metric_is_a_breach(base):
    f = at(base, TODAY, "rows_loaded", None)
    assert f.breach and f.cause == "missing"


def test_hard_limits_hold_while_a_band_is_learning():
    day = date(2026, 1, 6)
    assert at(healthy(), day, "run_minutes", 6).tier == "learning"
    assert at(healthy(), day, "run_minutes", 16).tier == "act"
    assert at(healthy(), day, "rows_loaded", 0).cause == "below_limit"


def test_one_past_outlier_does_not_hide_a_new_fault(base):
    h = {m: dict(s) for m, s in base.items()}
    h["rows_loaded"][TODAY - timedelta(days=5)] = 5000
    assert at(h, TODAY, "rows_loaded", 100).breach


def test_future_values_are_not_used(base):
    h = {m: dict(s) for m, s in base.items()}
    for i in range(1, 60):
        h["rows_loaded"][TODAY + timedelta(days=i)] = 1
    assert at(h, TODAY, "rows_loaded", 200).tier in ("ok", "log")


# The loop -------------------------------------------------------------------------------------------------------

def fault(metric, day, cause="low", tier="act"):
    return detect.Finding(metric, day.isoformat(), "normal", tier, cause, 1.0, 200.0, -30.0, 90, "rerun_partition")


def test_repeats_join_one_incident_and_one_intent(tmp_path):
    inc, out = tmp_path / "inc", tmp_path / "changes"
    (out / "0007-existing").mkdir(parents=True)
    for i in range(4):
        cause = "low" if i % 2 else "below_limit"
        s = detect.record([fault("rows_loaded", TODAY + timedelta(days=i), cause)], inc, out, BANDS)
        assert bool(s["opened"]) == (i == 0)
    assert sorted(p.name for p in out.iterdir()) == ["0007-existing", "0008-incident-rows-loaded"]
    data = json.loads(next(inc.glob("*.json")).read_text())
    assert len(data["days"]) == 4
    text = (out / "0008-incident-rows-loaded/intent.md").read_text()
    assert "status: draft" in text and "rerun_partition" in text


def test_only_breaches_are_recorded(tmp_path):
    findings = [fault("a", TODAY, tier=t) for t in ("ok", "learning", "log")]
    assert not any(detect.record(findings, tmp_path / "i", tmp_path / "o", BANDS).values())
    assert not list((tmp_path / "i").iterdir())


def test_weekly_cap_holds_drafts_back_then_releases_them(tmp_path):
    inc, out = tmp_path / "inc", tmp_path / "changes"
    many = lambda d: [fault(m, d) for m in BANDS["metrics"]]
    first = detect.record(many(TODAY), inc, out, BANDS)
    assert len(first["opened"]) == 5 and len(first["held_back"]) == 2 and len(list(out.iterdir())) == 3
    assert len(detect.record(many(TODAY + timedelta(days=1)), inc, out, BANDS)["held_back"]) == 2
    assert not detect.record(many(TODAY + timedelta(days=7)), inc, out, BANDS)["held_back"]
    assert len(list(out.iterdir())) == 5


def test_a_closed_fault_that_returns_opens_again(tmp_path):
    inc, out = tmp_path / "inc", tmp_path / "changes"
    detect.record([fault("rows_loaded", TODAY)], inc, out, BANDS)
    path = next(inc.glob("*.json"))
    path.write_text(json.dumps({**json.loads(path.read_text()), "status": "closed"}))
    assert detect.record([fault("rows_loaded", TODAY + timedelta(days=9))], inc, out, BANDS)["opened"]
    assert len(list(out.iterdir())) == 2
    assert detect.upward_feedback(inc)[0]["times_reopened"] == 1


def test_upward_feedback_holds_only_signatures_and_counts(tmp_path):
    detect.record([fault("rows_loaded", TODAY)], tmp_path / "i", tmp_path / "o", BANDS)
    rows = detect.upward_feedback(tmp_path / "i")
    assert [set(r) for r in rows] == [{"signature", "days_seen", "times_reopened"}]
    assert "rows_loaded" not in json.dumps(rows)


def test_cli_exit_codes(tmp_path, base):
    def run(history, day=TODAY):
        f = tmp_path / "h.jsonl"
        f.write_text(history if isinstance(history, str) else "".join(
            json.dumps({"day": d.isoformat(), "metric": m, "value": v}) + "\n" for m, s in history.items() for d, v in s.items()))
        return detect.main(["--history", str(f), "--day", day.isoformat(), "--incidents", str(tmp_path / "i"), "--out", str(tmp_path / "o")])
    assert run(base) == 0
    broken = {m: dict(s) for m, s in base.items()}
    broken["rows_loaded"][TODAY] = 3
    assert run(broken) == 1
    assert run('{"day": "2026-01-02", "metric": "rows_loaded", "value": NaN}\n') == 2
    assert run("not json\n") == 2
    assert run(base, date(2030, 1, 1)) == 2, "a date the calendar does not cover must not look healthy"


@pytest.mark.parametrize("edit", [
    lambda b: b["tiers"].update(act=1), lambda b: b["min_samples"].pop("holiday"), lambda b: b["min_samples"].update(holiday=1),
    lambda b: b.update(max_new_intents_per_week=0), lambda b: b["metrics"]["run_minutes"].update(min_spread=0),
    lambda b: b["metrics"]["run_minutes"].update(limits={}), lambda b: b["metrics"]["run_minutes"].update(direction="up"),
])
def test_unsafe_band_files_are_refused(tmp_path, edit):
    import yaml
    bands = copy.deepcopy(BANDS)
    edit(bands)
    f = tmp_path / "b.yaml"
    f.write_text(yaml.safe_dump(bands))
    with pytest.raises(ValueError):
        detect.load_bands(f)
