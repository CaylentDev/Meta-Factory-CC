"""G5: judge what was observed in staging, and write the release record.

``judge`` takes plain data collected by gates/staging.py and touches no cluster, so every rule here can be tested without one.
"""
import hashlib
import json
import re
from collections import Counter

from gates import paths, testrun
from gates.verdict import Verdict

PHASES = ("on_time", "late", "rerun")


def judge(spec: dict, change: str, head: str, seen: dict) -> Verdict:
    """``seen`` is described by what staging.py's ``observe`` returns. Anything missing from it is a failure."""
    ours = provenance(head, seen) + network(seen.get("network") or {})
    theirs = runs(spec, seen) + tables(spec, seen) + telemetry(spec, change, head, seen) + leaks(seen)
    theirs += testrun.thresholds(spec, seen.get("metrics") or {})
    # A wrong image or an open network path is the factory's own fault. Another build attempt cannot mend it.
    return Verdict("G5", ours + theirs, fixable=not ours, details={"metrics": seen.get("metrics"), "slos": slos(seen), "digest": seen.get("digest")})


def provenance(head: str, seen: dict) -> list[str]:
    """AC-12: the pods run the image that was built from this commit."""
    problems, digest = [], seen.get("digest") or ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return ["no image digest was recorded"]
    support = seen.get("support") or {}
    if not all(re.fullmatch(r"sha256:[0-9a-f]{64}", str(support.get(name))) for name in ("lakekeeper", "acceptance")):
        problems.append("the digests of the factory's own images were not recorded")
    if seen.get("revision") != head:
        problems.append(f"the image is labelled with commit {seen.get('revision')}, not {head}")
    running = seen.get("images") or {}
    for part in ("webserver", "daemon"):
        if not str(running.get(part, "")).endswith("@" + digest):
            problems.append(f"the {part} runs {running.get(part)}, not {digest}")
    return problems


def network(seen: dict) -> list[str]:
    """AC-13. Each value is a string of tries: R reached the production store, x did not."""
    problems = []
    # A new pod's first tries can fail while the cluster sets up its network. From its first success on it may lose none.
    if not re.fullmatch("x*R{5,}", seen.get("control", "")):
        problems.append(f"a production pod could not reach the production store, so the network test proves nothing: {seen.get('control')!r}")
    probes = seen.get("staging") or []
    if len(probes) < 3 or not all(re.fullmatch("x{5,}", p) for p in probes):
        problems.append(f"new staging pods reached the production store, or were not tested: {probes}")
    # A production pod that has only just started must refuse staging too. The control reached the old pod, lost it, and
    # reached the new one, all while staging was still trying. One lost try is not a restart, and does not undo one.
    if not re.fullmatch("x{20,}", seen.get("restart", "")):
        problems.append(f"staging reached a production pod as it started, or this was not tested: {seen.get('restart')!r}")
    if not re.fullmatch("x*R[Rx]*x{3,}[Rx]*R{5,}", seen.get("restart_control", "")) or not seen.get("restart_covered"):
        problems.append(f"the production store was not seen to restart while staging was trying, so that test proves nothing: {seen.get('restart_control')!r}")
    return problems


def runs(spec: dict, seen: dict) -> list[str]:
    problems = [seen["error"]] if seen.get("error") else []
    expected = seen.get("expected") or {}
    for phase in PHASES:
        want = Counter(expected.get(phase) or [])
        good = Counter(p for r in seen.get("runs") or [] if r["phase"] == phase and r["status"] == "SUCCESS" for p in r["partitions"])
        if not want:
            problems.append(f"the {phase} phase had nothing to run")
        elif want - good:
            problems.append(f"{phase}: no successful run for {', '.join(sorted(want - good))}")
    now, limit = slos(seen), spec["slos"]
    for name, value in now.items():
        if value is None:
            problems.append(f"{name} could not be measured")
        elif (value < limit[name]) if name == "success_rate" else (value > limit[name]):
            problems.append(f"{name} is {value}, against {limit[name]} in the spec")
    return problems


def slos(seen: dict) -> dict:
    """staging_run_minutes: time spent running, worst phase. freshness_minutes: delivery to last table written, worst phase."""
    found, ended = seen.get("runs") or [], {}
    if not found or any(not r.get("started") or not r.get("ended") for r in found) or not seen.get("delivered"):
        return {"staging_run_minutes": None, "freshness_minutes": None, "success_rate": None}
    busy = Counter()
    for r in found:
        busy[r["phase"]] += r["ended"] - r["started"]
        ended[r["phase"]] = max(ended.get(r["phase"], 0), r["ended"])
    return {"staging_run_minutes": round(max(busy.values()) / 60, 2),
            "freshness_minutes": round(max(ended[p] - seen["delivered"][p] for p in ended) / 60, 2),
            "success_rate": round(sum(r["status"] == "SUCCESS" for r in found) / len(found), 4)}


def tables(spec: dict, seen: dict) -> list[str]:
    """AC-10: late data changes the result, running everything again does not."""
    problems, by_phase = [], seen.get("tables") or {}
    if set(by_phase) != set(PHASES):
        return ["the output tables were not read after every phase"]
    names = [o["name"] for o in spec["outputs"]]
    for out in spec["outputs"]:
        name, now = out["name"], by_phase["rerun"].get(out["name"])
        if not now or not by_phase["late"].get(name):
            problems.append(f"{name} was not read")
            continue
        if now["digest"] != by_phase["late"][name]["digest"]:
            problems.append(f"{name} changed when every day was run again: {by_phase['late'][name]['rows']} rows, then {now['rows']}")
        if not now["rows"] or now["rows"] != now["rows_by_pyiceberg"]:
            problems.append(f"{name} has {now['rows']} rows, and {now['rows_by_pyiceberg']} when read by PyIceberg")
        if now["partition_by"] != [out["partition_by"]]:
            problems.append(f"{name} is partitioned by {now['partition_by']}, not {out['partition_by']}")
        forbidden = sorted({c.lower() for c in now["columns"]} & set(out["forbidden_fields"]))
        if forbidden:
            problems.append(f"{name} has forbidden columns: {', '.join(forbidden)}")
    if all((by_phase["on_time"].get(n) or {}).get("digest") == (by_phase["late"].get(n) or {}).get("digest") for n in names):
        problems.append("late corrections changed nothing in any output")
    return problems


def telemetry(spec: dict, change: str, head: str, seen: dict) -> list[str]:
    """Every run left its lineage events and a span from this commit."""
    slug, problems = paths.slug(change), []
    want = Counter(f"{slug}.{p}" for phase in PHASES for p in (seen.get("expected") or {}).get(phase) or [])
    events = seen.get("lineage") or []
    for kind in ("START", "COMPLETE"):
        missing = want - Counter(e["job"]["name"] for e in events if e["eventType"] == kind)
        if missing or not want:
            problems.append(f"{sum(missing.values())} runs left no lineage {kind} event")
    inputs, outputs = {i["name"] for i in spec["inputs"]}, {o["name"] for o in spec["outputs"]}
    for e in events:
        if e["eventType"] == "COMPLETE" and ({d["name"] for d in e["inputs"]}, {d["name"] for d in e["outputs"]}) != (inputs, outputs):
            problems.append(f"lineage for {e['job']['name']} does not list the spec's inputs and outputs")
            break
    spans = seen.get("spans") or []
    missing = want - Counter(f"{s.get('pipeline')}.{s.get('partition')}" for s in spans if s.get("revision") == head and s.get("ok"))
    if missing or not want:
        problems.append(f"{sum(missing.values())} runs left no successful trace from this commit")
    return problems


def leaks(seen: dict) -> list[str]:
    """AC-06 of the sample: identifiers and secrets stay out of logs. ``leaks`` maps each log searched to a number of lines."""
    found = seen.get("leaks")
    if not found:
        return ["the logs were not searched for identifiers"]
    return [f"{where} could not be searched" if lines is None else f"{lines} lines in {where} hold an identifier or a secret"
            for where, lines in found.items() if lines != 0]


def lock_digest(lock: dict) -> str:
    return hashlib.sha256(json.dumps(lock, sort_keys=True).encode()).hexdigest()


def release(change: str, spec: dict, head: str, lock_sha256: str, seen: dict, verdict: Verdict) -> dict:
    """What was accepted. Promotion deploys exactly this digest, and nothing without such a record."""
    if not verdict.passed:
        raise ValueError("only an accepted change gets a release record")
    return {"schema_version": "1.0", "change": change, "spec_id": spec["id"], "commit": head, "image": seen["image"], "digest": seen["digest"],
            "support": seen["support"], "lock_sha256": lock_sha256, "metrics": verdict.details["metrics"], "slos": verdict.details["slos"],
            "tables": {name: {k: t[k] for k in ("rows", "digest", "snapshot")} for name, t in seen["tables"]["rerun"].items()}}
