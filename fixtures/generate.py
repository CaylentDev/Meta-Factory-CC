"""Generate synthetic claims, providers and diagnosis codes, plus the answer key the evals check against.

    python -m fixtures.generate --seed 7 --start 2026-01-05 --days 7 --out DIR

Everything is invented. Social security numbers use area numbers the SSA never issues (900-999), and every identity
carries a marker string, so a leak into an output or a log can be found with a plain text search.
"""
import argparse
import csv
import json
import random
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from fixtures.calendar import Calendar

MARKER = "ZZPII"
VOLUME = {"normal": 200, "monday": 280, "month_end": 320, "weekend": 40, "holiday": 30}
SPECIALTIES = ("cardiology", "dermatology", "family medicine", "orthopedics", "radiology")
STATES = ("CO", "IL", "MO", "OH", "TX")
DIAGNOSES = [(f"SYN{i:03d}", f"synthetic condition {i}", ("acute", "chronic", "preventive")[i % 3]) for i in range(40)]

CLAIM_COLUMNS = ("claim_id", "member_id", "member_name", "ssn", "date_of_birth", "provider_id", "diagnosis_code",
                 "service_date", "submitted_date", "billed_amount")

# reason -> how to break an otherwise valid claim
BREAKS = {
    "missing_claim_id": {"claim_id": ""},
    "missing_service_date": {"service_date": ""},
    "missing_amount": {"billed_amount": ""},
    "non_positive_amount": {"billed_amount": "-10.00"},
    "submitted_before_service": {"submitted_date": None},  # filled in per claim
    "unknown_diagnosis": {"diagnosis_code": "SYN999"},
}


def member(rng: random.Random) -> dict:
    n = rng.randrange(5000)
    who = random.Random(f"member-{n}")  # the same member always has the same identity
    return {
        "member_id": f"{MARKER}-M{n:05d}",
        "member_name": f"{MARKER} Person{n}",
        "ssn": f"{900 + n % 100}-{who.randrange(10, 99)}-{who.randrange(1000, 9999)}",
        "date_of_birth": (date(1940, 1, 1) + timedelta(days=who.randrange(28000))).isoformat(),
    }


def generate(seed: int, start: date, days: int):
    """Return (claims, providers, diagnoses, answer_key)."""
    rng = random.Random(seed)
    calendar = Calendar()
    providers = [{"provider_id": f"P{i:04d}", "provider_name": f"Synthetic Clinic {i}",
                  "specialty": rng.choice(SPECIALTIES), "state": rng.choice(STATES)} for i in range(120)]
    claims, broken = [], Counter()
    final: dict[str, dict] = {}
    serial = 0
    for offset in range(days):
        day = start + timedelta(days=offset)
        base = VOLUME[calendar.day_type(day)]
        for _ in range(base + rng.randrange(-base // 20, base // 20 + 1)):
            serial += 1
            amount = rng.choice([rng.uniform(40, 900), rng.uniform(900, 9000), rng.uniform(9000, 30000)])
            claim = {
                "claim_id": f"C{seed:03d}{serial:07d}", **member(rng),
                # About 1 percent of providers are unknown: still valid, but unmatched.
                "provider_id": "P9999" if rng.random() < 0.01 else rng.choice(providers)["provider_id"],
                "diagnosis_code": rng.choice(DIAGNOSES)[0],
                "service_date": day.isoformat(),
                "submitted_date": (day + timedelta(days=rng.randrange(0, 15))).isoformat(),
                "billed_amount": f"{amount:.2f}",
            }
            roll = rng.random()
            if roll < 0.03:
                reason = rng.choice(sorted(BREAKS))
                claim.update({k: v for k, v in BREAKS[reason].items() if v is not None})
                if reason == "submitted_before_service":
                    claim["submitted_date"] = (day - timedelta(days=3)).isoformat()
                broken[reason] += 1
                claims.append(claim)
                continue
            claims.append(claim)
            final[claim["claim_id"]] = claim
            if roll < 0.05:  # exact duplicate delivery
                claims.append(dict(claim))
            elif roll < 0.08:  # corrected claim that arrives late and must win
                late = dict(claim, billed_amount=f"{amount + 100:.2f}",
                            submitted_date=(date.fromisoformat(claim["submitted_date"]) + timedelta(days=20)).isoformat())
                claims.append(late)
                final[claim["claim_id"]] = late
    rng.shuffle(claims)  # arrival order carries no information
    known = {p["provider_id"] for p in providers}
    key = {
        "seed": seed, "start": start.isoformat(), "days": days, "calendar": calendar.version, "marker": MARKER,
        "delivered_rows": len(claims),
        "valid_claims": len(final),
        "quarantined": dict(sorted(broken.items())),
        "matched_claims": sum(c["provider_id"] in known for c in final.values()),
        "high_cost_claims": sum(float(c["billed_amount"]) >= 10000 for c in final.values()),
        "billed_cents": sum(round(float(c["billed_amount"]) * 100) for c in final.values()),
        "claims_per_day": dict(sorted(Counter(c["service_date"] for c in final.values()).items())),
    }
    diagnoses = [dict(zip(("diagnosis_code", "description", "category"), d)) for d in DIAGNOSES]
    return claims, providers, diagnoses, key


def write(out: Path, seed: int, start: date, days: int) -> dict:
    claims, providers, diagnoses, key = generate(seed, start, days)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows, columns in (("claims", claims, CLAIM_COLUMNS), ("providers", providers, providers[0]), ("diagnosis_codes", diagnoses, diagnoses[0])):
        with open(out / f"{name}.csv", "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(columns), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    (out / "answer_key.json").write_text(json.dumps(key, indent=2) + "\n")
    return key


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--start", type=date.fromisoformat, required=True)
    ap.add_argument("--days", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    print(json.dumps(write(a.out, a.seed, a.start, a.days), indent=2))
