"""G5's rules, on recorded observations: AC-10, AC-12 and AC-13. evals/staging makes the observations for real."""
import copy
import json
import os
import socket
import subprocess
import sys
import time

import jsonschema
import pytest
import yaml
from conftest import CHANGE, ROOT

from gates import g5, staging

HEAD, DIGEST = "a" * 40, "sha256:" + "b" * 64
SPEC = yaml.safe_load((ROOT / CHANGE / "spec.yaml").read_text())
DAYS = {"on_time": ["2026-01-05", "2026-01-06"], "late": ["2026-01-05"], "rerun": ["2026-01-05", "2026-01-06"]}


def table(digest, columns, rows=10):
    return {"rows": rows, "digest": digest, "columns": columns, "partition_by": ["day(service_date)"], "rows_by_pyiceberg": rows, "snapshot": "1"}


def good():
    runs, clock = [], 1000.0
    delivered = {}
    for phase, days in DAYS.items():
        delivered[phase] = clock
        for day in days:
            runs.append({"phase": phase, "partitions": [day], "status": "SUCCESS", "started": clock + 5, "ended": clock + 15})
            clock += 20
    names = [f"claims_enrichment.{d}" for days in DAYS.values() for d in days]
    data = lambda items: [{"namespace": "lake", "name": i["name"]} for i in items]
    marts = lambda digest: {"marts.claims_enriched": table(digest, ["claim_id", "member_key"]), "marts.claims_quarantine": table("q", ["row_key"])}
    return {
        "image": "localhost:5001/pipeline", "digest": DIGEST, "revision": HEAD, "support": {"lakekeeper": DIGEST, "acceptance": DIGEST},
        "images": {c: f"localhost:5001/pipeline@{DIGEST}" for c in ("webserver", "daemon")},
        "network": {"control": "R" * 10, "staging": ["x" * 10] * 5, "restart": "x" * 80, "restart_control": "RRRxxxx" + "R" * 40, "restart_covered": True},
        "runs": runs, "delivered": delivered, "error": None, "expected": {**DAYS, "marker": "ZZPII"},
        "tables": {"on_time": marts("first"), "late": marts("corrected"), "rerun": marts("corrected")},
        "metrics": {"provider_match_rate": 0.99, "row_reconciliation": 0, "pii_leaks": 0},
        "lineage": [{"eventType": k, "job": {"name": n}, "inputs": data(SPEC["inputs"]), "outputs": data(SPEC["outputs"])} for n in names for k in ("START", "COMPLETE")],
        "spans": [{"pipeline": "claims_enrichment", "partition": n.split(".")[1], "revision": HEAD, "ok": True} for n in names],
        "leaks": {"logs of dagster": 0},
    }


def judge(seen):
    return g5.judge(SPEC, CHANGE, HEAD, seen)


def test_a_pod_whose_first_tries_fail_is_still_a_control():
    """On a slow runner a new production pod needs a moment before its network works."""
    seen = good()
    seen["network"].update(control="x" * 6 + "R" * 10, restart_control="xx" + "RRRxxxx" + "R" * 40)
    assert judge(seen).passed


def test_a_good_deployment_passes_and_gets_a_record():
    seen = good()
    verdict = judge(seen)
    assert verdict.passed, verdict.problems
    record = g5.release(CHANGE, SPEC, HEAD, "c" * 64, seen, verdict)
    jsonschema.validate(record, json.loads((ROOT / "schemas/release.schema.json").read_text()))
    assert (record["commit"], record["digest"]) == (HEAD, DIGEST)


def change(path, value):
    def apply(seen):
        *folders, last = path
        for f in folders:
            seen = seen[f]
        seen[last] = value(seen[last]) if callable(value) else value
    return apply


FACTORY_FAULTS = {
    "stale commit": (change(["revision"], "d" * 40), "labelled with commit"),
    "no label": (change(["revision"], None), "labelled with commit"),
    "another image is running": (change(["images", "daemon"], "localhost:5001/pipeline@sha256:" + "e" * 64), "the daemon runs"),
    "a pod is missing": (change(["images"], {}), "the webserver runs"),
    "no digest": (change(["digest"], ""), "no image digest"),
    "one new pod got through once": (change(["network", "staging", 3], "Rxxxxxxxxx"), "reached the production store"),
    "too few pods tried": (change(["network", "staging"], ["x" * 10]), "not tested"),
    "the control fails too": (change(["network", "control"], "x" * 10), "proves nothing"),
    "the control lost the store again": (change(["network", "control"], "xxRRRRRRxRRRRRR"), "proves nothing"),
    "the control only just got through": (change(["network", "control"], "x" * 30 + "RRRR"), "proves nothing"),
    "a slow start is not a restart": (change(["network", "restart_control"], "x" * 10 + "R" * 40), "was not seen to restart"),
    "a starting production pod let staging in": (change(["network", "restart"], "x" * 40 + "R" + "x" * 39), "as it started"),
    "the control ended last": (change(["network", "restart_covered"], False), "was not seen to restart"),
    "production never restarted": (change(["network", "restart_control"], "R" * 40), "was not seen to restart"),
    "production never came back": (change(["network", "restart_control"], "RRR" + "x" * 40), "was not seen to restart"),
    "one lost try is not a restart": (change(["network", "restart_control"], "R" * 20 + "x" + "R" * 40), "was not seen to restart"),
    "network not tested": (change(["network"], {}), "proves nothing"),
}
PIPELINE_FAULTS = {
    "the acceptance run stopped": (change(["error"], "RuntimeError: runs failed"), "runs failed"),
    "a day never ran": (change(["runs"], lambda r: r[1:]), "no successful run for 2026-01-05"),
    "a run failed": (change(["runs", 0, "status"], "FAILURE"), "no successful run"),
    "nothing was late": (change(["expected", "late"], []), "nothing to run"),
    "too slow": (change(["runs", 0, "ended"], 99999.0), "staging_run_minutes"),
    "stale": (change(["delivered", "late"], -9000.0), "freshness_minutes"),
    "timing missing": (change(["runs", 0, "ended"], None), "could not be measured"),
    "a rerun changed rows": (change(["tables", "rerun", "marts.claims_enriched", "digest"], "z"), "changed when every day was run again"),
    "late data ignored": (change(["tables", "on_time", "marts.claims_enriched", "digest"], "corrected"), "late corrections changed nothing"),
    "an output is empty": (change(["tables", "rerun", "marts.claims_quarantine", "rows"], 0), "has 0 rows"),
    "only DuckDB can read it": (change(["tables", "rerun", "marts.claims_enriched", "rows_by_pyiceberg"], 3), "read by PyIceberg"),
    "wrong partitioning": (change(["tables", "rerun", "marts.claims_enriched", "partition_by"], []), "is partitioned by"),
    "a forbidden column": (change(["tables", "rerun", "marts.claims_enriched", "columns"], ["claim_id", "SSN"]), "forbidden columns: ssn"),
    "an output is missing": (change(["tables", "rerun"], {}), "was not read"),
    "tables not read": (change(["tables"], {}), "not read after every phase"),
    "lineage missing": (change(["lineage"], []), "no lineage COMPLETE"),
    "lineage names another input": (change(["lineage", 1, "inputs"], []), "does not list the spec's inputs"),
    "a trace from another commit": (change(["spans", 0, "revision"], "d" * 40), "no successful trace"),
    "a metric is off": (change(["metrics", "row_reconciliation"], 1), "row_reconciliation is 1"),
    "nothing measured": (change(["metrics"], {}), "was not measured"),
    "an identifier in a log": (change(["leaks", "logs of dagster"], 2), "2 lines in logs of dagster"),
    "a log came back empty": (change(["leaks", "logs of dagster"], None), "could not be searched"),
    "logs not searched": (change(["leaks"], {}), "not searched"),
}


@pytest.mark.parametrize("name", FACTORY_FAULTS)
def test_a_wrong_image_or_an_open_network_halts(name):
    seen, (fault, why) = good(), FACTORY_FAULTS[name]
    fault(seen)
    verdict = judge(seen)
    assert any(why in p for p in verdict.problems), verdict.problems
    assert not verdict.fixable


@pytest.mark.parametrize("name", PIPELINE_FAULTS)
def test_a_pipeline_fault_goes_back_to_the_builder(name):
    seen, (fault, why) = good(), PIPELINE_FAULTS[name]
    fault(seen)
    verdict = judge(seen)
    assert any(why in p for p in verdict.problems), verdict.problems
    assert verdict.fixable


@pytest.mark.parametrize("missing", sorted(set(good()) - {"image", "error"}))
def test_anything_not_observed_is_a_failure(missing):
    seen = copy.deepcopy(good())
    del seen[missing]
    assert judge(seen).problems


def test_a_failed_change_gets_no_record():
    seen = good()
    seen["metrics"] = {}
    with pytest.raises(ValueError):
        g5.release(CHANGE, SPEC, HEAD, "c" * 64, seen, judge(seen))


# The deploy program around it, without a cluster -------------------------------------------------------------------

class Cluster(staging.Staging):
    """Everything but the cluster."""

    def __init__(self, state, seen=None, error=None):
        super().__init__(state)
        self.seen, self.error, self.downs = seen, error, 0

    def down(self, files=True):
        self.downs += 1

    def observe(self, *args):
        if self.error:
            raise self.error
        return self.seen


def decide(cluster):
    return cluster.judge(ROOT, HEAD, CHANGE, SPEC, "c" * 64)


def test_an_accepted_change_leaves_a_record(tmp_path):
    cluster = Cluster(tmp_path, good())
    assert decide(cluster).passed and cluster.downs == 2
    assert json.loads((tmp_path / "staging/release.json").read_text())["digest"] == DIGEST


def test_a_refused_change_leaves_observations_and_no_record(tmp_path):
    seen = good()
    seen["revision"] = "d" * 40
    assert not decide(Cluster(tmp_path, seen)).passed
    assert [f.name for f in (tmp_path / "staging").iterdir()] == ["observations.json"]


def test_a_second_pod_with_another_image_is_not_hidden(tmp_path):
    """While one pod replaces another, both are listed, in any order."""
    def pod(digest):
        return {"status": {"containerStatuses": [{"name": c, "imageID": f"localhost:5001/pipeline@{digest}"} for c in ("webserver", "daemon")]}}
    other = "sha256:" + "d" * 64
    for digests, clean in (([DIGEST], True), ([DIGEST, DIGEST], True), ([other, DIGEST], False), ([DIGEST, other], False)):
        cluster = staging.Staging(tmp_path)
        cluster.k = lambda *a, **k: json.dumps({"items": [pod(d) for d in digests] + [{"status": {}}]})
        assert (g5.provenance(HEAD, {**good(), "images": cluster.running()}) == []) is clean


def test_a_lost_try_after_the_restart_does_not_undo_it():
    assert g5.network({**good()["network"], "restart_control": "RRxxxxRRRRRxRRRRR"}) == []


def reach(s3: int, catalog: int, seconds: float):
    env = {**os.environ, "S3_HOST": f"127.0.0.1:{s3}", "LAKE_CATALOG": f"http://127.0.0.1:{catalog}/catalog"}
    return subprocess.Popen([sys.executable, "-c", staging.REACH, str(seconds)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_a_new_pod_waits_until_both_stores_answer():
    with socket.socket() as s3, socket.socket() as catalog:
        for s in (s3, catalog):
            s.bind(("127.0.0.1", 0))
        s3.listen()
        ports = s3.getsockname()[1], catalog.getsockname()[1]
        out, err = reach(*ports, 1).communicate(timeout=20)
        assert not out and f"no connection to 127.0.0.1:{ports[1]}: " in err  # one store is not enough, and it says why
        waiting = reach(*ports, 30)
        time.sleep(1.5)
        assert waiting.poll() is None
        catalog.listen()
        assert "stores answer" in waiting.communicate(timeout=20)[0] and waiting.returncode == 0


@pytest.mark.parametrize("reached", [True, False])
def test_only_probes_start_before_the_stores_answer(tmp_path, reached):
    cluster, pods = staging.Staging(tmp_path), []
    cluster.acceptance = "localhost:5001/acceptance@" + DIGEST

    def k(*args, stdin=None, **kw):
        if "create" in args:
            pods.append(json.loads(stdin))
        if "pod" in args and "get" in args:
            init = [{"state": {"terminated": {"exitCode": 0 if reached else 1}}}] if pods[-1]["spec"]["initContainers"] else []
            main = {"terminated": {"exitCode": 0}} if reached or not init else {"waiting": {"reason": "PodInitializing"}}
            return json.dumps({"status": {"phase": "Succeeded" if "terminated" in main else "Failed", "initContainerStatuses": init, "containerStatuses": [{"state": main}]}})
        return "no connection to s3:8333: refused" if "reach" in args else "done"
    cluster.k = k
    if reached:
        assert cluster.pod("staging", ["true"]) == (0, "done", "")
    else:
        with pytest.raises(staging.StagingFailed, match="no connection to s3:8333: refused") as failed:
            cluster.pod("staging", ["true"])
        assert not failed.value.fixable  # the pipeline is not to blame
    assert pods[-1]["spec"]["initContainers"][0]["command"][2] == staging.REACH
    cluster.pod("prod-sim", ["true"])
    assert not pods[-1]["spec"]["initContainers"]
    del pods[:]
    cluster.network()
    probes = [p for p in pods if p["metadata"]["namespace"] == "staging"]
    assert len(probes) == 6 and not any(p["spec"]["initContainers"] for p in probes)


@pytest.mark.parametrize("ok", [True, False])
def test_images_are_kept_only_for_an_accepted_change(tmp_path, monkeypatch, ok):
    monkeypatch.setattr(staging, "sh", lambda *a, **k: a[-1].mkdir())
    seen = good()
    seen["revision"] = HEAD if ok else "d" * 40
    cluster = Cluster(tmp_path, seen)
    cluster.save = True
    assert decide(cluster).passed is ok and (tmp_path / "staging/registry").exists() is ok


@pytest.mark.parametrize("fixable", [True, False])
def test_a_deploy_that_breaks_is_a_failure_and_cleans_up(tmp_path, fixable):
    cluster = Cluster(tmp_path, error=staging.StagingFailed("no luck for ZZPII-M00001", fixable=fixable))
    verdict = decide(cluster)
    assert not verdict.passed and verdict.fixable is fixable and "ZZPII-M" not in verdict.problems[0]
    assert cluster.downs == 2 and not (tmp_path / "staging/release.json").exists()


@pytest.mark.parametrize("text", ["", "[1]", "not json", "null"])
def test_a_malformed_measurement_counts_as_none(text):
    assert staging.parse(text) == {}

