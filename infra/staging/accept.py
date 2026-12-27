"""Exercise a deployed pipeline and report what happened. Runs in the cluster, from the acceptance image.

    python accept.py bootstrap [WAREHOUSE...]   create the bucket and the catalog's warehouses
    python accept.py run TABLE...               deliver data, run every day through Dagster, print one line of JSON

For gates/production.py, each printing one line of JSON:

    seed | snapshots | tables TABLE... | copy TABLE... | backfill DAY... | restore '{"table": "snapshot ID or null"}'

It judges nothing. gates/g5.py and gates/production.py decide what the observations mean.
"""
import json
import os
import sys
import time
import urllib.request

from factory_runtime import lake

DEADLINE = 1200  # seconds for one backfill


def post(url: str, body: dict) -> dict:
    request = urllib.request.Request(url, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as answer:
        return json.loads(answer.read() or b"{}")


def bootstrap(warehouses: list[str]):
    import boto3
    key, secret, host = os.environ["S3_KEY_ID"], os.environ["S3_KEY_SECRET"], f"http://{os.environ['S3_HOST']}"
    boto3.client("s3", endpoint_url=host, aws_access_key_id=key, aws_secret_access_key=secret, region_name="us-east-1").create_bucket(Bucket="lake")
    management = os.environ["LAKE_CATALOG"].removesuffix("/catalog") + "/management/v1"
    post(f"{management}/bootstrap", {"accept-terms-of-use": True})
    for name in warehouses:
        post(f"{management}/warehouse", {
            "warehouse-name": name,
            "storage-profile": {"type": "s3", "bucket": "lake", "key-prefix": name, "endpoint": host, "region": "us-east-1",
                                "path-style-access": True, "flavor": "s3-compat", "sts-enabled": False, "remote-signing-enabled": False},
            "storage-credential": {"type": "s3", "credential-type": "access-key", "access-key-id": key, "secret-access-key": secret}})


# Dagster ---------------------------------------------------------------------------------------------------------------

def graphql(query: str, **variables) -> dict:
    answer = post("http://dagster:3000/graphql", {"query": query, "variables": variables})
    if answer.get("errors"):
        raise RuntimeError(f"Dagster refused: {answer['errors'][0]['message']}")
    return answer["data"]


def assets() -> list[dict]:
    """Every asset the deployed code defines. A pipeline that fails to load, or has none, is an error."""
    data = graphql("{ workspaceOrError { ... on Workspace { locationEntries { locationOrLoadError { __typename ... on PythonError { message } } } } } "
                   "assetNodes { assetKey { path } isPartitioned } }")
    for entry in data["workspaceOrError"]["locationEntries"]:
        if entry["locationOrLoadError"]["__typename"] == "PythonError":
            raise RuntimeError(f"definitions.py does not load: {entry['locationOrLoadError']['message'][-800:]}")
    found = [{"path": n["assetKey"]["path"]} for n in data["assetNodes"] if n["isPartitioned"]]
    if not found:
        raise RuntimeError("definitions.py has no partitioned asset")
    return found


def backfill(phase: str, days: list[str]) -> list[dict]:
    """Run these days through Dagster's own backfill, as an operator would. Returns one entry per run."""
    data = graphql("""mutation($p: LaunchBackfillParams!) { launchPartitionBackfill(backfillParams: $p) {
        __typename ... on LaunchBackfillSuccess { backfillId } ... on PythonError { message } } }""",
                   p={"assetSelection": assets(), "partitionNames": days, "title": phase})["launchPartitionBackfill"]
    if "backfillId" not in data:
        raise RuntimeError(f"the backfill was refused: {data}")
    end = time.time() + DEADLINE
    while True:
        state = graphql("""query($id: String!, $f: RunsFilter!) {
            partitionBackfillOrError(backfillId: $id) { ... on PartitionBackfill { status } }
            runsOrError(filter: $f) { ... on Runs { results { runId status startTime endTime tags { key value } } } } }""",
                        id=data["backfillId"], f={"tags": [{"key": "dagster/backfill", "value": data["backfillId"]}]})
        status = state["partitionBackfillOrError"].get("status", "MISSING")
        runs = state["runsOrError"]["results"]
        if status not in ("REQUESTED", "CANCELING") and all(r["endTime"] for r in runs):
            break
        if time.time() > end:
            raise RuntimeError(f"the {phase} backfill was still {status} after {DEADLINE} seconds")
        time.sleep(2)
    out = []
    for r in runs:
        tags = {t["key"]: t["value"] for t in r["tags"]}
        one = tags.get("dagster/partition")
        span = [d for d in days if tags.get("dagster/asset_partition_range_start", "~") <= d <= tags.get("dagster/asset_partition_range_end", "")]
        out.append({"phase": phase, "partitions": [one] if one else span, "status": r["status"], "started": r["startTime"], "ended": r["endTime"]})
    return out


# Tables ----------------------------------------------------------------------------------------------------------------

def open_catalog(warehouse: str | None = None):
    from pyiceberg.catalog import load_catalog
    return load_catalog("lake", type="rest", uri=os.environ["LAKE_CATALOG"], warehouse=warehouse or os.environ["LAKE_WAREHOUSE"], **{
        "s3.endpoint": f"http://{os.environ['S3_HOST']}", "s3.access-key-id": os.environ["S3_KEY_ID"], "s3.secret-access-key": os.environ["S3_KEY_SECRET"],
        "s3.region": "us-east-1", "s3.path-style-access": "true"})


def tables(names: list[str]) -> dict:
    """What each output holds now, and the snapshot that a rollback would name."""
    catalog = open_catalog()
    out = {}
    for name in names:
        table = catalog.load_table(name)
        row = lake.rows(f"select count(*) as n, coalesce(md5(string_agg(t::varchar, chr(10) order by t::varchar)), '') as digest from lake.{name} t")[0]
        fields = {f.source_id: f for f in table.spec().fields}
        out[name] = {"rows": row["n"], "digest": row["digest"], "columns": [f.name for f in table.schema().fields],
                     "partition_by": [f"{f.transform}({table.schema().find_column_name(i)})" for i, f in fields.items()],
                     # Read by a second Iceberg implementation, so a file only DuckDB can read does not pass.
                     "rows_by_pyiceberg": table.scan().to_arrow().num_rows,
                     "snapshot": str(table.current_snapshot().snapshot_id)}
    return out


def run(outputs: list[str]) -> dict:
    from fixtures import scenario
    seen = {"runs": [], "delivered": {}, "tables": {}, "error": None}
    try:
        on_time, late, providers, diagnoses, key = scenario.deliveries()
        first, corrected = scenario.partitions(on_time), scenario.partitions(late)
        seen["expected"] = {"on_time": first, "late": corrected, "rerun": first, "marker": key["marker"]}
        scenario.load(on_time, providers, diagnoses)
        for phase, days in (("on_time", first), ("late", corrected), ("rerun", first)):
            if phase == "late":
                scenario.load(late)
            seen["delivered"][phase] = time.time()
            seen["runs"] += backfill(phase, days)
            if any(r["status"] != "SUCCESS" for r in seen["runs"]):
                raise RuntimeError(f"runs failed in the {phase} backfill")
            seen["tables"][phase] = tables(outputs)
    except Exception as exc:  # the report must always arrive; G5 fails on any error in it
        seen["error"] = f"{type(exc).__name__}: {str(exc)[:1500]}"
    return seen


# Production ------------------------------------------------------------------------------------------------------------

def every_table(catalog) -> list[str]:
    return sorted(".".join(t) for ns in catalog.list_namespaces() for t in catalog.list_tables(ns))


def snapshots() -> dict:
    """{table: ID of its current snapshot, or null if nothing was ever written} for the whole warehouse."""
    catalog = open_catalog()
    current = {name: catalog.load_table(name).current_snapshot() for name in every_table(catalog)}
    return {name: s and str(s.snapshot_id) for name, s in current.items()}


def seed() -> dict:
    """Deliver everything the sources have sent, and name the days it covers."""
    from fixtures import scenario
    on_time, late, providers, diagnoses, _ = scenario.deliveries()
    scenario.load(on_time + late, providers, diagnoses)
    return {"days": sorted({*scenario.partitions(on_time), *scenario.partitions(late)})}


def copy_inputs(names: list[str]) -> dict:
    """Empty this warehouse, then copy the inputs into it from production."""
    source, here = open_catalog("production"), open_catalog()
    if os.environ["LAKE_WAREHOUSE"] == "production":
        raise RuntimeError("the shadow run must not use the production warehouse")
    for name in every_table(here):
        here.drop_table(name)
    copied = {}
    for name in names:
        rows = source.load_table(name).scan().to_arrow()
        here.create_namespace_if_not_exists(name.rsplit(".", 1)[0])
        here.create_table(name, schema=rows.schema).append(rows)
        copied[name] = rows.num_rows
    return copied


def restore(wanted: dict) -> dict:
    """Return each table to the snapshot recorded for it, by ID. A table with none recorded did not exist, and is dropped."""
    catalog = open_catalog()
    for name, snapshot in wanted.items():
        if snapshot is None:
            if catalog.table_exists(name):
                catalog.drop_table(name)
            continue
        table = catalog.load_table(name)
        if str(table.current_snapshot().snapshot_id) != snapshot:
            table.manage_snapshots().rollback_to_snapshot(int(snapshot)).commit()
    return snapshots()


COMMANDS = {"run": run, "tables": tables, "snapshots": lambda _: snapshots(), "seed": lambda _: seed(), "copy": copy_inputs,
            "backfill": lambda days: {"runs": backfill("production", days)}, "restore": lambda args: restore(json.loads(args[0]))}

if __name__ == "__main__":
    if sys.argv[1] == "bootstrap":
        bootstrap(sys.argv[2:] or [os.environ["LAKE_WAREHOUSE"]])
    else:
        print("OBSERVED " + json.dumps(COMMANDS[sys.argv[1]](sys.argv[2:])))
