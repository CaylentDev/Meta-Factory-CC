"""Run a pipeline's locked tests and measurements at one commit, confined and offline.

Pipeline code is written by an agent, so it runs like an agent: as an unprivileged user, on an exported copy, with no
network, no credential and no sight of the repository. Limit: it shares a process with the tests that call it, so code
written to deceive could fake a result. The code review looks for that; this program cannot.
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from gates import paths, workspace
from gates.g1 import criterion_of
from gates.redact import redact
from gates.run_agent import AGENT_USER
from gates.verdict import Verdict

COMPARE = {"==": lambda a, b: a == b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b}


class RunFailed(RuntimeError):
    pass


def confined(repo, rev: str, change: str, command: list[str], result: str, timeout: int) -> tuple[bytes, str]:
    """Run ``command`` on an export of ``rev``. Returns the bytes of .out/``result`` and the end of its output."""
    holder = Path(tempfile.mkdtemp(prefix="tests-ws-"))
    holder.chmod(0o755)
    space = holder / "work"
    try:
        workspace.build(repo, rev, "build", change, space)
        (space / ".out").mkdir()
        subprocess.run(["chown", f"{AGENT_USER}:", str(space / ".out")], check=True)
        env = {"PATH": os.environ["PATH"], "HOME": str(space / ".out"), "TMPDIR": str(space / ".out"), "LANG": "C.UTF-8", "TZ": "UTC",
               "PYTHONPATH": f"{space}:{space}/infra/runtime", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
               "FACTORY_TARGET": "local", "FACTORY_DB": str(space / ".out/lake.db"), "FACTORY_HASH_KEY": "offline-tests-only-not-a-secret"}
        try:
            run = subprocess.run([str(paths.ROOT / "gates/run_confined.sh"), "--offline", "--hide", str(Path(repo).resolve()), str(space), AGENT_USER,
                                  ".out", "--", *command], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RunFailed(f"no result after {timeout} seconds") from None
        tail = redact((run.stdout + run.stderr)[-4000:])[0]
        file = space / ".out" / result
        if not file.is_file() or file.is_symlink():
            raise RunFailed(f"exit code {run.returncode} and no result file: {tail[-1500:]}")
        return file.read_bytes(), tail
    finally:
        shutil.rmtree(holder, ignore_errors=True)


def run_tests(repo, rev: str, change: str, timeout: int = 900) -> dict[str, dict]:
    """{test id: {"outcome": passed|failed|error|skipped, "message": ...}}"""
    folder = f"evals/{paths.slug(change)}"
    raw, tail = confined(repo, rev, change, [sys.executable, "-m", "pytest", folder, "-c", "/dev/null", "--rootdir", ".", "-p", "no:cacheprovider", "-q",
                                             "--tb=short", "--junitxml=.out/results.xml"], "results.xml", timeout)
    found = {}
    try:
        cases = list(ET.fromstring(raw).iter("testcase"))
    except ET.ParseError as exc:
        raise RunFailed(f"unreadable results: {exc}") from None
    for case in cases:
        name = f"{case.get('classname', '').replace('.', '/')}.py::{case.get('name')}"
        bad = next((c for c in case if c.tag in ("failure", "error", "skipped")), None)
        outcome = {"failure": "failed", None: "passed"}.get(bad.tag if bad is not None else None, bad.tag if bad is not None else "")
        if name in found:
            raise RunFailed(f"{name} was reported twice")
        found[name] = {"outcome": outcome, "message": redact((bad.text or bad.get("message") or "")[-800:])[0] if bad is not None else ""}
    if not found:
        raise RunFailed(f"no tests ran: {tail[-800:]}")
    return found


def red(spec: dict, results: dict) -> Verdict:
    """AC-07, first half: before the build, every criterion has a test, and a test that fails."""
    verdict = Verdict("red")
    broken = [name for name, r in results.items() if r["outcome"] in ("error", "skipped")]
    verdict.problems += [f"{name} could not run before the build ({results[name]['outcome']})" for name in sorted(broken)]
    for criterion in (c["id"] for c in spec["acceptance_criteria"]):
        mine = [r["outcome"] for name, r in results.items() if criterion_of(name) == criterion]
        if not mine:
            verdict.problems.append(f"{criterion} has no test")
        elif "failed" not in mine:
            verdict.problems.append(f"every test for {criterion} already passes with nothing built")
    return verdict


def green(expected: list[str], results: dict) -> Verdict:
    """AC-07, second half: the same tests, no fewer, all pass. A skipped test is not a pass."""
    verdict = Verdict("G2", fixable=True)
    for name in sorted(set(expected) | set(results)):
        now = results.get(name)
        if now is None:
            verdict.problems.append(f"{name} no longer runs")
        elif name not in expected:
            verdict.problems.append(f"{name} was not there when the tests were locked")
        elif now["outcome"] != "passed":
            verdict.problems.append(f"{name} {now['outcome']}: {now['message']}")
    return verdict


def thresholds(spec: dict, values: dict) -> list[str]:
    """Which of the spec's numbers are missing or out of range."""
    problems = []
    for item in spec["evals"]:
        value = values.get(item["id"])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            problems.append(f"{item['id']} was not measured")
        elif not COMPARE[item["op"]](value, item["threshold"]):
            problems.append(f"{item['id']} is {value}, and must be {item['op']} {item['threshold']}")
    return problems


def measure(repo, rev: str, change: str, spec: dict, timeout: int = 900) -> Verdict:
    """G3: run the locked evals/<pipeline>/measure.py and hold its numbers against the spec's thresholds."""
    verdict = Verdict("G3", fixable=True)
    try:
        raw, _ = confined(repo, rev, change, [sys.executable, f"evals/{paths.slug(change)}/measure.py", "--out", ".out/metrics.json"], "metrics.json", timeout)
        values = json.loads(raw)
        if not isinstance(values, dict):
            raise ValueError("not a JSON object")
    except (RunFailed, ValueError) as exc:
        verdict.problems.append(f"measurement failed: {exc}")
        return verdict
    verdict.problems += thresholds(spec, values)
    verdict.details["metrics"] = {i["id"]: values.get(i["id"]) for i in spec["evals"]}
    return verdict
