"""Compare one day's metrics with the bands. No model is involved, so the same input always gives the same answer.

    python -m maintain.detect --history metrics.jsonl --day 2026-03-02 --incidents incidents/ --out changes/

``metrics.jsonl`` holds one {"day": "YYYY-MM-DD", "metric": ..., "value": ...} per line. Exit code: 0 quiet, 1 breach,
2 the check itself could not run.
"""
import argparse
import hashlib
import json
import math
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

import yaml

from fixtures.calendar import DAY_TYPES, Calendar

ROOT = Path(__file__).resolve().parent.parent
TIERS = ("log", "investigate", "act")
DIRECTIONS = ("both", "low", "high")


@dataclass(frozen=True)
class Finding:
    metric: str
    day: str
    day_type: str
    tier: str          # ok | learning | log | investigate | act
    cause: str         # in_band | too_few_samples | low | high | below_limit | above_limit | missing
    value: float | None
    usual: float | None
    distance: float | None
    samples: int
    route: str

    @property
    def breach(self) -> bool:
        return self.tier in ("investigate", "act")

    @property
    def signature(self) -> str:
        """Groups repeats of one fault. Holds no value, date or free text."""
        side = {"below_limit": "low", "above_limit": "high"}.get(self.cause, self.cause)
        return hashlib.sha256(f"{self.metric}|{side}".encode()).hexdigest()[:12]


def load_bands(path=ROOT / "bands.yaml") -> dict:
    bands = yaml.safe_load(Path(path).read_text())
    levels = [bands["tiers"][t] for t in TIERS]
    if not 0 < levels[0] < levels[1] < levels[2]:
        raise ValueError("tiers must increase: log < investigate < act")
    if set(bands["min_samples"]) != set(DAY_TYPES) or min(bands["min_samples"].values()) < 3:
        raise ValueError("min_samples needs every day type, each at least 3")
    if bands["max_new_intents_per_week"] < 1 or not bands["metrics"]:
        raise ValueError("bands need at least one metric and one intent per week")
    for name, m in bands["metrics"].items():
        if m["direction"] not in DIRECTIONS or m["min_spread"] <= 0 or not m["limits"]:
            raise ValueError(f"{name}: needs a direction, a positive min_spread and at least one limit")
    return bands


def load_history(path) -> dict[str, dict[date, float]]:
    history: dict[str, dict[date, float]] = {}
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        value = float(row["value"])
        if not math.isfinite(value):
            raise ValueError(f"line {n}: value is not a finite number")
        history.setdefault(row["metric"], {})[date.fromisoformat(row["day"])] = value  # the last write for a day wins
    return history


def assess(metric: str, rule: dict, series: dict[date, float], day: date, bands: dict, calendar: Calendar) -> Finding:
    kind = calendar.day_type(day)
    oldest = day - timedelta(days=bands["history_days"])
    past = [v for d, v in series.items() if max(oldest, calendar.start) <= d < day and calendar.day_type(d) == kind]
    value = series.get(day)

    def result(tier, cause, usual=None, distance=None):
        return Finding(metric, day.isoformat(), kind, tier, cause, value, usual, distance, len(past), rule["route"])

    if value is None:
        return result("investigate", "missing")
    if value < rule["limits"].get("min", -math.inf):
        return result("act", "below_limit")
    if value > rule["limits"].get("max", math.inf):
        return result("act", "above_limit")
    if len(past) < bands["min_samples"][kind]:
        return result("learning", "too_few_samples")
    usual = statistics.median(past)
    # Median absolute deviation, scaled to match a standard deviation. One past outlier cannot widen the band.
    spread = max(1.4826 * statistics.median(abs(v - usual) for v in past), rule["min_spread"])
    # Few samples make the spread look smaller than it is, and some day types have only a handful a year.
    # Widen it by 4/n: 50 percent at 8 samples, 2 percent at 200.
    spread *= 1 + 4 / len(past)
    distance = round((value - usual) / spread, 3)
    side = "low" if distance < 0 else "high"
    if rule["direction"] not in ("both", side):
        return result("ok", "in_band", usual, distance)
    tier = next((t for t in reversed(TIERS) if abs(distance) >= bands["tiers"][t]), None)
    return result(tier or "ok", side if tier else "in_band", usual, distance)


def assess_day(history, day: date, bands: dict, calendar: Calendar) -> list[Finding]:
    return [assess(m, rule, history.get(m, {}), day, bands, calendar) for m, rule in bands["metrics"].items()]


# Incidents --------------------------------------------------------------------------------------------------------

def record(findings, incidents: Path, out: Path, bands: dict) -> dict:
    """Write incident records and draft intents. One open incident per signature, and a weekly cap on new drafts."""
    incidents.mkdir(parents=True, exist_ok=True)
    summary = {"opened": [], "repeated": [], "held_back": []}
    for f in (f for f in findings if f.breach):
        path = incidents / f"{f.signature}.json"
        old = json.loads(path.read_text()) if path.exists() else None
        if old and old["status"] == "open":
            if f.day not in old["days"]:
                old["days"].append(f.day)
            old["latest"] = asdict(f)
            _save(path, old)
            summary["repeated"].append(f.signature)
            if old["intent"]:
                continue
            incident = old  # held back earlier: try again below
        else:
            # A closed fault that returns is a new incident; its history stays on record.
            incident = {"schema_version": "1.0", "signature": f.signature, "status": "open", "opened": f.day,
                        "days": [f.day], "intent": None, "intent_day": None, "latest": asdict(f),
                        "earlier": (old["earlier"] + [{"opened": old["opened"], "days": len(old["days"]), "intent_day": old["intent_day"]}]) if old else []}
            summary["opened"].append(f.signature)
        if _drafts_this_week(incidents, date.fromisoformat(f.day)) >= bands["max_new_intents_per_week"]:
            summary["held_back"].append(f.signature)
        else:
            incident["intent"] = _draft_intent(f, out, bands)
            incident["intent_day"] = f.day
        _save(path, incident)
    return summary


def _save(path: Path, data: dict):
    path.write_text(json.dumps(data, indent=2) + "\n")


def _drafts_this_week(incidents: Path, day: date) -> int:
    week = day.isocalendar()[:2]
    count = 0
    for p in incidents.glob("*.json"):
        data = json.loads(p.read_text())
        drafted = [data["intent_day"]] + [e["intent_day"] for e in data["earlier"]]
        count += sum(bool(d) and date.fromisoformat(d).isocalendar()[:2] == week for d in drafted)
    return count


def _draft_intent(f: Finding, out: Path, bands: dict) -> str:
    taken = [int(p.name[:4]) for p in out.glob("[0-9][0-9][0-9][0-9]-*")]
    folder = out / f"{max(taken, default=0) + 1:04d}-incident-{f.metric.replace('_', '-')}"
    folder.mkdir(parents=True)
    unit = bands["metrics"][f.metric]["unit"]
    usual = "not known" if f.usual is None else f"{f.usual:g} {unit}"
    got = "no value" if f.value is None else f"{f.value:g} {unit}"
    route = f"`{f.route}`, if the person agrees" if f.tier == "act" and f.route != "none" else "none"
    (folder / "intent.md").write_text(f"""---
id: "{folder.name}"
title: "Investigate {f.metric}"
status: draft
source: "band breach {f.signature}"
---

# Intent: investigate `{f.metric}`

Written by the band detector. A person decides whether to fix, schedule or dismiss it.

| Fact | Value |
| --- | --- |
| Date and day type | {f.day}, {f.day_type} |
| Observed | {got} |
| Usual for this day type | {usual}, from {f.samples} past days |
| Reason | {f.cause}, tier {f.tier} |
| Proposed route | {route} |

If dismissed, change `bands.yaml` so the same false alarm does not return.
""")
    return folder.name


def upward_feedback(incidents: Path) -> list[dict]:
    """What a child factory may send to L2: signatures and counts. No values, dates, names or prose."""
    rows = [json.loads(p.read_text()) for p in sorted(incidents.glob("*.json"))]
    return [{"signature": r["signature"], "days_seen": len(r["days"]), "times_reopened": len(r["earlier"])} for r in rows]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", required=True, type=Path)
    ap.add_argument("--day", required=True, type=date.fromisoformat)
    ap.add_argument("--incidents", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    try:
        bands = load_bands()
        findings = assess_day(load_history(a.history), a.day, bands, Calendar())
        summary = record(findings, a.incidents, a.out, bands)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"detector could not run: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"findings": [asdict(f) for f in findings], **summary}, indent=2))
    return int(any(f.breach for f in findings))


if __name__ == "__main__":
    sys.exit(main())
