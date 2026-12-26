"""bootstrap | check V | rollback, run inside the cluster."""
import json
import sys
import urllib.request

S3 = {"s3.endpoint": "http://s3:8333", "s3.access-key-id": "stagingkey", "s3.secret-access-key": "stagingsecret",
      "s3.region": "us-east-1", "s3.path-style-access": "true"}


def post(path, body):
    req = urllib.request.Request("http://lakekeeper:8181" + path, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(req) as r:
        print(path, r.status)


def bootstrap():
    import boto3
    boto3.client("s3", endpoint_url="http://s3:8333", aws_access_key_id="stagingkey", aws_secret_access_key="stagingsecret",
                 region_name="us-east-1").create_bucket(Bucket="lake")
    post("/management/v1/bootstrap", {"accept-terms-of-use": True})
    post("/management/v1/warehouse", {
        "warehouse-name": "staging",
        "storage-profile": {"type": "s3", "bucket": "lake", "key-prefix": "wh", "endpoint": "http://s3:8333", "region": "us-east-1",
                            "path-style-access": True, "flavor": "s3-compat", "sts-enabled": False, "remote-signing-enabled": False},
        "storage-credential": {"type": "s3", "credential-type": "access-key", "access-key-id": "stagingkey", "secret-access-key": "stagingsecret"}})


def table():
    from pyiceberg.catalog import load_catalog
    return load_catalog("l", type="rest", uri="http://lakekeeper:8181/catalog", warehouse="staging", **S3).load_table("marts.enriched")


def check(v):
    rows = table().scan().to_arrow()
    ids, total = rows["claim_id"].to_pylist(), sum(rows["amount"].to_pylist())
    print(f"rows={len(ids)} distinct={len(set(ids))} total={total}")
    assert len(ids) == len(set(ids)) == 1000 and total == v * sum(range(1000))


def rollback():
    t = table()
    # Lakekeeper lists snapshots in no particular order, so the first in the list is not the oldest.
    first = min(t.snapshots(), key=lambda s: s.sequence_number).snapshot_id
    before = t.scan(snapshot_id=first).to_arrow()
    print("time travel rows", before.num_rows)
    t.manage_snapshots().rollback_to_snapshot(first).commit()
    check(1)


{"bootstrap": bootstrap, "check": lambda: check(int(sys.argv[2])), "rollback": rollback}[sys.argv[1]]()
