"""Deliver the synthetic claims the way a source system would: most on time, corrections later.

The same steps run in two places, so a pipeline meets in staging what it met in its tests:

    offline   ``prepare()`` loads the data and runs the pipeline itself
    staging   infra/staging/accept.py loads it and runs it through Dagster, and ``prepare()`` only returns the answer key
"""
from datetime import date

from factory_runtime import lake
from factory_runtime.run import run_partition

from fixtures.generate import generate

SEED, START, DAYS = 7, date(2026, 1, 5), 7
RAW = {
    "claims": {"claim_id": "varchar", "member_id": "varchar", "member_name": "varchar", "ssn": "varchar", "date_of_birth": "date",
               "provider_id": "varchar", "diagnosis_code": "varchar", "service_date": "date", "submitted_date": "date", "billed_amount": "decimal(12,2)"},
    "providers": {"provider_id": "varchar", "provider_name": "varchar", "specialty": "varchar", "state": "varchar"},
    "diagnosis_codes": {"diagnosis_code": "varchar", "description": "varchar", "category": "varchar"},
}


def deliveries():
    """(on time, late, providers, diagnosis codes, answer key). Late rows are corrections to claims already delivered."""
    claims, providers, diagnoses, key = generate(SEED, START, DAYS)
    first: dict[str, str] = {}
    for c in claims:
        if c["claim_id"]:
            first[c["claim_id"]] = min(first.get(c["claim_id"], c["submitted_date"]), c["submitted_date"])
    late = [c for c in claims if c["claim_id"] and c["submitted_date"] > first[c["claim_id"]]]
    on_time = [c for c in claims if not c["claim_id"] or c["submitted_date"] == first[c["claim_id"]]]
    return on_time, late, providers, diagnoses, key


def partitions(claims: list[dict]) -> list[str]:
    """The days to run for these rows. A row with no service date belongs to the day it was submitted."""
    return sorted({c["service_date"] or c["submitted_date"] for c in claims})


def load(claims=(), providers=(), diagnosis_codes=()):
    """Append rows to the raw tables, creating them if needed. An empty string becomes null."""
    con = lake.connect()
    try:
        con.execute("create schema if not exists lake.raw")
        for name, items in (("claims", claims), ("providers", providers), ("diagnosis_codes", diagnosis_codes)):
            columns = RAW[name]
            con.execute(f"create table if not exists lake.raw.{name} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
            if items:
                con.execute(f"create or replace temp table incoming ({', '.join(f'{c} varchar' for c in columns)})")
                con.executemany(f"insert into incoming values ({', '.join('?' * len(columns))})", [[r[c] or None for c in columns] for r in items])
                con.execute(f"insert into lake.raw.{name} select {', '.join(f'cast({c} as {t})' for c, t in columns.items())} from incoming")
    finally:
        con.close()


def prepare(pipeline: str) -> dict:
    """Make sure the pipeline has processed every delivery, and return the answer key."""
    on_time, late, providers, diagnoses, key = deliveries()
    if lake.target() == "local":
        load(on_time, providers, diagnoses)
        for day in partitions(on_time):
            run_partition(pipeline, day)
        load(late)
        for day in partitions(late):
            run_partition(pipeline, day)
    return key
