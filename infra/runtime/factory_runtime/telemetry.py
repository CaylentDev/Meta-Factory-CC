"""OpenLineage events and an OpenTelemetry span for each pipeline run.

Both go to the collector named by FACTORY_COLLECTOR, over plain HTTP inside the cluster. With no collector set, nothing is
sent. They carry dataset names, states and durations, never row values.
"""
import json
import os
import secrets
import time
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

PRODUCER = "https://github.com/CaylentDev/Meta-Factory-CC"
SCHEMA = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"


def _post(port: int, path: str, body: dict):
    host = os.environ.get("FACTORY_COLLECTOR")
    if host:
        request = urllib.request.Request(f"http://{host}:{port}{path}", json.dumps(body).encode(), {"content-type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as answer:
            answer.read()


class Report:
    def __init__(self, pipeline: str, partition: str):
        self.pipeline, self.partition, self.nodes = pipeline, partition, []
        self.id, self.inputs, self.outputs = str(uuid.uuid4()), [], []

    def lineage(self, manifest: dict):
        """Inputs are dbt sources. Outputs are the models that exist as tables."""
        def dataset(schema, name):
            return {"namespace": "lake", "name": f"{schema}.{name}"}
        self.inputs = [dataset(s["schema"], s["identifier"]) for s in manifest.get("sources", {}).values()]
        self.outputs = [dataset(n["schema"], n["alias"]) for n in manifest.get("nodes", {}).values()
                        if n["resource_type"] == "model" and n["config"]["materialized"] != "ephemeral"]

    def event(self, kind: str):
        _post(8088, "/lineage", {
            "eventType": kind, "eventTime": datetime.now(timezone.utc).isoformat(), "producer": PRODUCER, "schemaURL": SCHEMA,
            "run": {"runId": self.id}, "job": {"namespace": "factory", "name": f"{self.pipeline}.{self.partition}"},
            "inputs": self.inputs, "outputs": self.outputs})

    def span(self, started: int, ok: bool):
        attributes = {"pipeline": self.pipeline, "partition": self.partition, "revision": os.environ.get("FACTORY_REVISION", "unknown")}
        _post(4318, "/v1/traces", {"resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": self.pipeline}}]},
            "scopeSpans": [{"scope": {"name": "factory_runtime"}, "spans": [{
                "traceId": self.id.replace("-", ""), "spanId": secrets.token_hex(8), "name": "run_partition", "kind": 1,
                "startTimeUnixNano": str(started), "endTimeUnixNano": str(time.time_ns()), "status": {"code": 1 if ok else 2},
                "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()]}]}]}]})


@contextmanager
def run(pipeline: str, partition: str):
    report, started = Report(pipeline, partition), time.time_ns()
    report.event("START")
    try:
        yield report
    except BaseException:
        report.event("FAIL")
        report.span(started, False)
        raise
    report.event("COMPLETE")
    report.span(started, True)
