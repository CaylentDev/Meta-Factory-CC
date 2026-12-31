"""AC-18: the report cannot say pass for something that was not shown. Also the live checks of AC-19 and AC-20, on a GitHub in memory."""
import json
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from conftest import ROOT
from test_github_controls import GOOD, OWNER, Hub

from gates import controls, github, live, release, specdoc, verify

LISTED = yaml.safe_load((ROOT / "evals/checks.yaml").read_text())
FAULTS = yaml.safe_load((ROOT / "evals/faults.yaml").read_text())["faults"]
CHECKS = LISTED["checks"]


def level(check):
    return check["id"].split(".")[1]


def full():
    """What pytest reports when every test in the map passed."""
    found = {}
    for check in CHECKS:
        tests = check.get("tests", [])
        for i, test in enumerate(tests):
            cases = max(check["cases"] - len(tests) + 1, 1) if i == 0 else 1
            if len(found.get(test, [])) < cases:
                found[test] = [{"case": f"{test}[{n}]", "status": "pass", "ms": 1} for n in range(cases)]
    return found


def made(found, levels=("L", "C", "G"), probes="pass"):
    entries = [verify.suite("L", found)] + [verify.entry(f, "pass", "2 of 9 tests failed") for f in FAULTS]
    for check in CHECKS:
        if level(check) not in levels:
            entries.append(verify.entry(check, "not_requested", "not run"))
        elif "probe" in check:
            entries.append(verify.entry(check, probes, "seen"))
        else:
            entries.append(verify.from_tests(check, found))
    return verify.report("a" * 40, False, list(levels), entries, LISTED["exit_criteria"])


def status(report, check):
    return next(e["status"] for e in report["checks"] if e["id"] == check)


def test_a_complete_run_passes_and_fits_the_schema():
    report = made(full())
    assert report["result"] == "pass" and set(report["summary"]) == {"pass"} and set(report["exit_criteria"].values()) == {"pass"}
    slower = full()
    slower["test_lock.py::test_hook_ignores_other_tools"][0]["ms"] = 999
    assert made(slower)["fingerprint"] == report["fingerprint"], "only findings change the fingerprint"
    other = full()
    other["test_lock.py::test_hook_ignores_other_tools"][0]["status"] = "fail"
    assert made(other)["fingerprint"] != report["fingerprint"]


@pytest.mark.parametrize("fault, expected", [("skipped", "skipped"), ("fail", "fail"), ("error", "error"), ("missing", "error"), ("fewer cases", "error")])
def test_a_check_that_did_not_really_pass_fails_the_report(fault, expected):
    found, test = full(), "test_lock.py::test_confined_agent_cannot_change_protected_files"
    if fault == "missing":
        del found[test]
    elif fault == "fewer cases":
        found[test].pop()
    else:
        found[test][3]["status"] = fault
    report = made(found)
    assert status(report, "AC-03.L.neg.1") == expected
    assert report["result"] == "fail" and report["exit_criteria"]["EX2"] == ("not_proven" if expected == "skipped" else "fail")


def test_an_attack_counts_only_if_its_control_passed():
    found = full()
    found["test_policy_cli.py::test_sample_spec_is_allowed"][0]["status"] = "fail"  # OPA now refuses everything
    report = made(found)
    assert {status(report, e["id"]) for e in report["checks"] if e["criterion"] == "AC-02" and e["kind"] != "positive"} == {"error"}
    assert status(report, "AC-03.L.neg.1") == "pass" and report["exit_criteria"]["EX3"] == "fail"


def test_a_test_outside_the_map_still_counts():
    found = {**full(), "test_new.py::test_x": [{"case": "test_x", "status": "skipped", "ms": 1}]}
    report = made(found)
    assert status(report, "ALL.L.suite.1") == "fail" and report["result"] == "fail"
    assert verify.suite("L", {})["status"] == "fail", "no test at all is not a pass"


def test_what_was_not_run_is_not_proven():
    report = made(full(), levels=("L",))
    assert report["result"] == "pass" and report["exit_criteria"] == {"EX1": "not_proven", "EX2": "pass", "EX3": "pass", "EX4": "not_proven"}
    assert made(full(), probes="skipped")["result"] == "fail", "asked for, but skipped"
    assert made(full(), probes="skipped")["exit_criteria"]["EX4"] == "not_proven"
    assert verify.exit_criteria({"EX1": ["AC-99.L"]}, []) == {"EX1": "not_proven"}, "a criterion that names no check"


def test_junit_is_read_as_written():
    text = """<testsuites><testsuite><testcase classname="evals.gates.test_a" name="test_x[1]" time="0.5"/><testcase classname="evals.gates.test_a" name="test_x[2]"><failure/></testcase>
    <testcase classname="test_b" name="test_y"><skipped/></testcase><testcase classname="test_b" name="test_z"><error/></testcase></testsuite></testsuites>"""
    found = verify.read_junit(text)
    assert [c["status"] for c in found["test_a.py::test_x"]] == ["pass", "fail"] and found["test_a.py::test_x"][0]["ms"] == 500
    assert found["test_b.py::test_y"][0]["status"] == "skipped" and found["test_b.py::test_z"][0]["status"] == "error"


def test_the_map_covers_every_criterion_and_names_only_real_tests():
    ids = [c["id"] for c in CHECKS + FAULTS]
    assert not [i for i, n in Counter(ids).items() if n > 1]
    kinds = {}
    for check in CHECKS:
        kinds.setdefault(check["id"].split(".")[0], set()).add(check["id"].split(".")[2])
        assert ("probe" in check) == (level(check) == "G") and ("probe" not in check or check["probe"] in live.PROBES)
    spec = specdoc.load_yaml((ROOT / "changes/0001-golden-batch-elt/spec.yaml").read_text())
    assert kinds == {c["id"]: {"pos", "neg"} for c in spec["acceptance_criteria"]}
    for check in CHECKS:
        criterion, lvl, kind, _ = check["id"].split(".")
        assert kind == "pos" or any(c["id"].startswith(f"{criterion}.{lvl}.pos") for c in CHECKS), f"{check['id']} has no control"
    files = {f.name: f.read_text() for f in (ROOT / "evals").rglob("test_*.py")}
    for test in {t for c in CHECKS for t in c.get("tests", [])}:
        file, name = test.split("::")
        assert f"\ndef {name}(" in files[file], test
    for fault in FAULTS:
        assert (ROOT / fault["file"]).read_text().count(fault["find"]) == 1 and fault["find"] != fault["replace"], fault["id"]
        assert all((ROOT / t.split("::")[0]).is_file() for t in fault["tests"]), fault["id"]


# Live checks ------------------------------------------------------------------------------------------------------

LINK = "https://github.com/CaylentDev/Meta-Factory-CC/actions/runs/9"
RUN = {"id": 9, "event": "push", "conclusion": "success", "run_attempt": 1, "html_url": LINK, "head_sha": controls.head(), "path": release.RUN_WORKFLOW}
RUNS = "GET actions/workflows/{}/runs?branch=main&status=completed&per_page=1"
PROVE = RUNS.format("prove-controls.yml") + f"&head_sha={controls.head()}"
JOBS = "GET actions/runs/9/jobs?per_page=100"
PUSHED = "GET activity?ref=refs/heads/factory/run-9-1&per_page=100"


def by(login, kind="push", after="h"):
    return {"activity_type": kind, "after": after, "actor": {"login": login}}


def history():
    return {RUNS.format("factory-run.yml"): {"workflow_runs": [dict(RUN)]}, "GET actions/runs/9/approvals": [],
            JOBS: {"jobs": [{"name": "Build and staging", "steps": [{"name": live.MODEL_STEP, "conclusion": "success"}]}]},
            "GET pulls?state=all&head=CaylentDev:factory/run-9-1": [{"number": 3, "html_url": "p", "user": {"login": github.bot("builder")}, "head": {"sha": "h"}}],
            "GET commits/h/statuses": [{**GOOD, "target_url": LINK}], "GET pulls/3/files": [{"filename": "pipelines/claims_enrichment/definitions.py"}],
            PUSHED: [by(OWNER, "branch_deletion"), by(github.bot("builder")), by(github.bot("test-author"), "branch_creation", "g")]}


def test_an_untouched_live_run_is_accepted():
    assert live.probe("live_run", Hub(history()))[0] == "pass"
    build = yaml.safe_load((ROOT / release.RUN_WORKFLOW).read_text())["jobs"]["build"]
    steps = {s.get("name"): s for s in build["steps"]}
    assert build["name"] == "Build and staging" and live.MODEL_STEP in steps and "continue-on-error" not in steps[live.MODEL_STEP]
    assert "--adapter claude" in steps["Run the factory"]["run"]


@pytest.mark.parametrize("fault", ["failed", "never ran", "another workflow", "started again", "approved by hand", "no model", "pull request by a person", "pushed by a person",
                                   "pushed by nobody known", "pushed after acceptance", "pushes not shown", "first push not shown",
                                   "accepted by another run", "accepted by another site", "another pipeline"])
def test_a_run_with_a_human_step_is_not(fault):
    seen = history()
    run, pull = seen[RUNS.format("factory-run.yml")], seen["GET pulls?state=all&head=CaylentDev:factory/run-9-1"][0]
    if fault == "failed":
        run["workflow_runs"][0]["conclusion"] = "failure"
    elif fault == "never ran":
        run["workflow_runs"] = []
    elif fault == "another workflow":
        run["workflow_runs"][0]["path"] = ".github/workflows/ci.yml"
    elif fault == "started again":
        run["workflow_runs"][0]["run_attempt"] = 2
    elif fault == "approved by hand":
        seen["GET actions/runs/9/approvals"] = [{"user": {"login": OWNER}, "state": "approved"}]
    elif fault == "no model":
        seen[JOBS]["jobs"][0]["steps"][0]["conclusion"] = "skipped"
    elif fault == "pull request by a person":
        pull["user"]["login"] = OWNER
    elif fault == "pushed by a person":
        seen[PUSHED][1] = by(OWNER)
    elif fault == "pushed by nobody known":
        seen[PUSHED][1]["actor"] = None
    elif fault == "pushed after acceptance":
        seen[PUSHED][1]["after"] = "x"
    elif fault == "pushes not shown":
        seen[PUSHED] = []
    elif fault == "first push not shown":
        seen[PUSHED].pop()
    elif fault == "accepted by another run":
        seen["GET commits/h/statuses"][0]["target_url"] = LINK + "9"
    elif fault == "accepted by another site":
        seen["GET commits/h/statuses"][0]["target_url"] = "https://example.invalid/other/runs/9"
    else:
        seen["GET pulls/3/files"] = [{"filename": "pipelines/other/definitions.py"}]
    assert live.probe("live_run", Hub(seen))[0] == "fail"


def installed(app, **change):
    a = github.IDENTITIES["apps"][app]
    return Hub({"GET installation?client_id=Iv1": {"app_slug": a["slug"], "account": {"login": "CaylentDev"}, "permissions": {**a["permissions"], "metadata": "read"}, **change}})


def test_apps_with_exactly_their_permissions_are_accepted():
    assert not any(controls.permissions(installed(app), app, "Iv1") for app in github.IDENTITIES["apps"])


@pytest.mark.parametrize("change", [{"permissions": {"contents": "read", "pull_requests": "write"}}, {"permissions": {"contents": "read"}},
                                    {"permissions": {"contents": "read", "pull_requests": "read", "issues": "write"}}, {"account": {"login": "x"}}, {"app_slug": "x"}])
def test_an_app_with_another_permission_is_not(change):
    assert controls.permissions(installed("reviewer", **change), "reviewer", "Iv1")


def ago(**time):
    return (datetime.now(timezone.utc) - timedelta(**time)).isoformat()


def proof():
    """What a fresh run of prove-controls.yml leaves on GitHub."""
    steps = [{"name": live.PERMISSIONS_STEP, "conclusion": "success"}]
    jobs = [{"name": f"Attack as {a}", "conclusion": "success", "started_at": ago(hours=1), "steps": [dict(s) for s in steps]} for a in github.IDENTITIES["apps"]]
    return {PROVE: {"workflow_runs": [dict(RUN)]}, JOBS: {"jobs": jobs}, "GET rules/branches/main": [{"ruleset_id": 1}], "GET rulesets/1": {"updated_at": ago(hours=2)}}


@pytest.mark.parametrize("fault", [None, "one failed", "one was not asked", "no steps"])
def test_every_app_must_have_shown_its_permissions(fault):
    seen = proof()
    jobs = seen[JOBS]["jobs"]
    if fault == "one failed":
        jobs[0]["steps"][0]["conclusion"] = "failure"
    elif fault == "one was not asked":
        jobs.pop()
    elif fault == "no steps":
        jobs[0]["steps"] = []
    assert live.probe("app_permissions", Hub(seen))[0] == ("fail" if fault else "pass")
    attack = yaml.safe_load((ROOT / ".github/workflows/prove-controls.yml").read_text())["jobs"]["attack"]
    assert [s for s in attack["steps"] if s.get("name") == live.PERMISSIONS_STEP and "continue-on-error" not in s]


@pytest.mark.parametrize("probe", ["attacks", "app_permissions"])
@pytest.mark.parametrize("fault", ["another commit", "never at this commit", "too old", "one job too old", "rules edited since", "no rules"])
def test_an_old_control_proof_does_not_count(probe, fault):
    seen = proof()
    assert live.probe(probe, Hub(seen))[0] == "pass"
    jobs = seen[JOBS]["jobs"]
    if fault == "another commit":
        seen[PROVE]["workflow_runs"][0]["head_sha"] = "0" * 40
    elif fault == "never at this commit":
        seen[PROVE]["workflow_runs"] = []
    elif fault == "too old":
        seen["GET rulesets/1"]["updated_at"] = ago(days=30)
        for job in jobs:
            job["started_at"] = ago(days=8)
    elif fault == "one job too old":  # only the failed jobs of a run were started again
        seen["GET rulesets/1"]["updated_at"] = ago(days=30)
        jobs[-1]["started_at"] = ago(days=8)
    elif fault == "rules edited since":
        seen["GET rulesets/1"]["updated_at"] = ago(minutes=5)
    else:
        seen["GET rules/branches/main"] = []
    assert live.probe(probe, Hub(seen))[0] == "fail"


def test_the_other_live_checks_read_what_the_workflows_left(monkeypatch):
    seen = proof()
    assert live.probe("attacks", Hub(seen))[0] == "pass"
    seen[JOBS]["jobs"].pop(0)
    assert live.probe("attacks", Hub(seen))[0] == "fail"
    released = {RUNS.format("production.yml"): {"workflow_runs": [RUN]}}
    said = [{"user": {"login": OWNER}, "state": "approved", "environments": [{"name": "production"}]}]
    assert live.probe("release_history", Hub({**released, "GET actions/runs/9/approvals": said}))[0] == "pass"
    assert live.probe("release_history", Hub({**released, "GET actions/runs/9/approvals": []}))[0] == "fail"
    assert live.probe("ruleset", Hub())[0] == "error" and live.probe("production_gate", Hub())[0] == "fail", "no answer is never a pass"
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert live.probe("ruleset")[0] == "skipped"


def test_the_written_report_is_the_judged_one(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(verify, "pytest", lambda *a, **k: full())
    monkeypatch.setattr(verify, "plant", lambda faults: [verify.entry(f, "pass", "red") for f in faults])
    out = tmp_path / "r.json"
    assert verify.main(["--out", str(out)]) == 0
    assert json.loads(out.read_text())["levels_requested"] == ["L"]
    monkeypatch.setattr(verify, "pytest", lambda *a, **k: {})
    assert verify.main(["--out", str(out)]) == 1 and json.loads(out.read_text())["result"] == "fail"
