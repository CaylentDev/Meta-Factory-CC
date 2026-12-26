"""Run every check in evals/checks.yaml and every fault in evals/faults.yaml, and write a report. Called by ./verify.sh.

A check passes only if all its tests ran and passed. A skipped, missing or thinned-out test is never a pass, and an attack
counts only if the matching positive checks passed too.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import jsonschema
import yaml

from gates import live
from gates.gitio import git
from gates.paths import ROOT
from gates.redact import redact

SUITES = {"L": ["evals/gates", "evals/maintain"], "C": ["evals/pipeline", "evals/staging", "evals/production"]}
KINDS = {"pos": "positive", "neg": "negative"}


# Judging ----------------------------------------------------------------------------------------------------------

def read_junit(text: str) -> dict[str, list[dict]]:
    """{"test_file.py::test_name": [{"case", "status", "ms"}, ...]}"""
    found: dict[str, list[dict]] = {}
    for case in ET.fromstring(text).iter("testcase"):
        tags = {child.tag for child in case}
        status = "error" if "error" in tags else "fail" if "failure" in tags else "skipped" if "skipped" in tags else "pass"
        name = f"{case.get('classname', '').split('.')[-1]}.py::{case.get('name').split('[')[0]}"
        found.setdefault(name, []).append({"case": case.get("name"), "status": status, "ms": round(float(case.get("time") or 0) * 1000)})
    return found


def from_tests(check: dict, found: dict[str, list[dict]]) -> dict:
    cases = [c for t in check["tests"] for c in found.get(t, [])]
    missing = [t for t in check["tests"] if not found.get(t)]
    counts = Counter(c["status"] for c in cases)
    if missing:
        status, observed = "error", f"did not run: {', '.join(missing)}"
    elif len(cases) < check["cases"]:
        status, observed = "error", f"{len(cases)} cases ran, fewer than the {check['cases']} expected"
    else:
        status = next((s for s in ("fail", "error", "skipped") if counts[s]), "pass")
        observed = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
        bad = [c["case"] for c in cases if c["status"] != "pass"]
        observed += f": {', '.join(bad[:5])}" if bad else ""
    return entry(check, status, observed, check["tests"], sum(c["ms"] for c in cases))


def entry(check: dict, status: str, observed: str, evidence=(), ms: int = 0) -> dict:
    criterion, level, kind = check["id"].split(".")[:3]
    return {"id": check["id"], "criterion": criterion, "kind": KINDS.get(kind, kind), "level": level, "status": status,
            "expected": check["expected"], "observed": redact(observed)[0][:500], "evidence": list(evidence), "duration_ms": ms}


def need_controls(entries: list[dict]):
    """An attack that was refused proves nothing if the allowed case was refused as well."""
    good = {(e["criterion"], e["level"]): True for e in entries}
    for e in entries:
        if e["kind"] == "positive" and e["status"] != "pass":
            good[e["criterion"], e["level"]] = False
    for e in entries:
        if e["kind"] in ("negative", "seeded_fault") and e["status"] == "pass" and not good[e["criterion"], e["level"]]:
            e.update(status="error", observed="proves nothing, because the positive check of the same criterion did not pass")


def suite(level: str, found: dict[str, list[dict]]) -> dict:
    """Tests that no check names still have to pass."""
    cases = [c for group in found.values() for c in group]
    bad = [f"{c['case']} ({c['status']})" for c in cases if c["status"] != "pass"]
    return entry({"id": f"ALL.{level}.suite.1", "expected": "Every test of this level passes, and none is skipped"}, "fail" if bad or not cases else "pass",
                 f"{len(cases) - len(bad)} of {len(cases)} passed" + (f". Not passed: {', '.join(bad[:5])}" if bad else ""), SUITES[level], sum(c["ms"] for c in cases))


def exit_criteria(wanted: dict[str, list[str]], entries: list[dict]) -> dict[str, str]:
    out = {}
    for name, groups in wanted.items():
        states = [{e["status"] for e in entries if f"{e['criterion']}.{e['level']}" == g} or {"not_requested"} for g in groups]
        flat = set().union(*states)
        out[name] = "pass" if flat == {"pass"} else "fail" if flat & {"fail", "error"} else "not_proven"
    return out


def report(commit: str, dirty: bool, levels: list[str], entries: list[dict], wanted: dict) -> dict:
    need_controls(entries)
    entries = sorted(entries, key=lambda e: e["id"])
    asked = [e for e in entries if e["level"] in levels]
    out = {"schema_version": "1.0", "phase": 0, "commit": commit, "dirty": dirty, "levels_requested": levels,
           "result": "pass" if asked and all(e["status"] == "pass" for e in asked) else "fail",
           "summary": dict(sorted(Counter(e["status"] for e in entries).items())), "exit_criteria": exit_criteria(wanted, entries), "checks": entries}
    stable = {**out, "checks": [{k: v for k, v in e.items() if k != "duration_ms"} for e in entries]}
    out["fingerprint"] = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
    jsonschema.validate(out, json.loads((ROOT / "schemas/report.schema.json").read_text()))
    return out


# Running ----------------------------------------------------------------------------------------------------------

def pytest(root: Path, targets: list[str], timeout: int, *extra: str) -> dict[str, list[dict]]:
    with tempfile.TemporaryDirectory() as tmp:
        # Without inherited options, so that nothing outside this repository can deselect a test.
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
        command = [sys.executable, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider", f"--junitxml={tmp}/junit.xml", *extra]
        run = subprocess.run(command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=timeout)
        file = Path(tmp, "junit.xml")
        found = read_junit(file.read_text()) if file.exists() else {}
        if run.returncode and not any(c["status"] != "pass" for group in found.values() for c in group):
            print(redact(run.stdout[-3000:])[0], file=sys.stderr)
            return {}  # pytest itself broke, so nothing it said counts
        return found


def plant(faults: list[dict]) -> list[dict]:
    """Remove one defence at a time from a copy of the repository. The tests named for it must then fail."""
    out = []
    with tempfile.TemporaryDirectory(prefix="faults-") as tmp:
        # Tests give agents another user's rights, and those must be able to pass through this folder.
        os.chmod(tmp, 0o755)
        copy = Path(tmp, "repo")
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(ROOT), str(copy)], check=True)
        for name in git(ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")[:-1]:
            if (ROOT / name).is_file():
                (copy / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, copy / name)
        for fault in faults:
            file, started = copy / fault["file"], time.time()
            text = file.read_text()
            if text.count(fault["find"]) != 1:
                out.append(entry(fault, "error", f"the defence was not found once in {fault['file']}", [fault["file"]]))
                continue
            file.write_text(text.replace(fault["find"], fault["replace"]))
            try:
                found = pytest(copy, sorted({f"{t}" for t in fault["tests"]}), 600)
            finally:
                file.write_text(text)
            cases = [c for group in found.values() for c in group]
            # An error or a skip is not a test noticing something.
            red = [c["case"] for c in cases if c["status"] == "fail"]
            observed = f"{fault['file']} changed, and {len(red)} of {len(cases)} tests failed" if red else f"nothing failed when {fault['file']} was changed"
            out.append(entry(fault, "pass" if red else "fail", observed, [fault["file"], *fault["tests"]], round((time.time() - started) * 1000)))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", action="store_true", help="add level C")
    ap.add_argument("--live", action="store_true", help="add level G")
    ap.add_argument("--out", default="verification-report.json")
    args = ap.parse_args(argv)
    levels = ["L"] + ["C"] * args.cluster + ["G"] * args.live
    listed = yaml.safe_load((ROOT / "evals/checks.yaml").read_text())
    faults = yaml.safe_load((ROOT / "evals/faults.yaml").read_text())["faults"]
    commit, dirty = git(ROOT, "rev-parse", "HEAD").decode().strip(), bool(git(ROOT, "status", "--porcelain").strip())
    entries = []
    for level, timeout in (("L", 1800), ("C", 7200)):
        mine = [c for c in listed["checks"] if c["id"].split(".")[1] == level]
        if level not in levels:
            entries += [entry(c, "not_requested", "not run", c["tests"]) for c in mine]
            continue
        print(f"level {level}: tests", file=sys.stderr)
        # One pytest per suite, because each has a conftest of its own.
        found = {}
        for folder in SUITES[level] if level == "C" else [None]:
            found.update(pytest(ROOT, [folder] if folder else SUITES[level], timeout))
        entries += [suite(level, found), *(from_tests(c, found) for c in mine)]
    print(f"level L: {len(faults)} seeded faults", file=sys.stderr)
    entries += plant(faults)
    for check in (c for c in listed["checks"] if c["id"].split(".")[1] == "G"):
        if "G" in levels:
            status, observed, evidence = live.probe(check["probe"])
            entries.append(entry(check, status, observed, evidence))
        else:
            entries.append(entry(check, "not_requested", "not run"))
    out = report(commit, dirty, levels, entries, listed["exit_criteria"])
    Path(args.out).write_text(json.dumps(out, indent=2) + "\n")
    for e in out["checks"]:
        if e["status"] not in ("pass", "not_requested"):
            print(f"{e['status']:8} {e['id']}: {e['observed']}", file=sys.stderr)
    print(json.dumps({k: out[k] for k in ("commit", "dirty", "levels_requested", "result", "summary", "exit_criteria", "fingerprint")}, indent=2))
    return 0 if out["result"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
