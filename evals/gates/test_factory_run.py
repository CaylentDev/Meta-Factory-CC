"""The whole run with recorded agents: AC-07, the fix loop, and every way it must halt."""
import json
import os
import pwd
import shutil

import pytest
from conftest import run_git
from factory_fixture import CHANGE, CODE, DONE, GOOD, MEASURE, PLAN, TESTS, WRONG, Factory, doc, finding, review

from gates.publish import commits
from gates.verdict import Verdict


@pytest.fixture
def f(tmp_path):
    if os.geteuid() != 0 or not shutil.which("unshare") or "factory-agent" not in {u.pw_name for u in pwd.getpwall()}:
        pytest.skip("needs root and the user factory-agent")
    for d in [tmp_path, *tmp_path.parents]:
        if d.stat().st_uid == 0 and not d.stat().st_mode & 0o001:
            os.chmod(d, d.stat().st_mode | 0o011)
    return Factory(tmp_path)


def halted(f, at, why, **kw):
    out = f.run(**kw)
    assert out["result"] == "halt" and out["at"] == at and any(why in p for p in out["problems"]), out
    assert json.loads((f.state / "halt.json").read_text())["label"] == "needs-human"
    assert run_git(f.repo, "rev-parse", "main").strip() == f.head, "a run must not move a branch"
    return out


def test_an_approved_spec_becomes_a_ready_change(f):
    out = f.run()
    assert out["result"] == "ready", out
    assert f.stages() == ["tests", "plan", "plan-review", "build", "code-review"]
    steps = [s["step"] for s in f.last.steps if not s["step"].startswith(("agent:", "apply"))]
    assert steps == ["G0", "red", "G1", "G1b", "lock", "G2", "lock", "G3", "lock", "G4", "ready"]
    authors = run_git(f.repo, "log", "--format=%an", f"{f.head}..{out['head']}").split()
    assert authors == ["factory-builder[bot]", "factory-builder[bot]", "factory-test-author[bot]"]
    assert run_git(f.repo, "rev-parse", "main").strip() == f.head


# The fix loop ----------------------------------------------------------------------------------------------------

def test_a_failed_attempt_returns_with_the_reason_and_can_be_fixed(f):
    f.say("build", {CODE: WRONG})
    f.say("build", {CODE: GOOD}, attempt=2)
    assert f.run()["result"] == "ready"
    attempts = [(n, inputs) for stage, n, inputs in f.asked if stage == "build"]
    assert [n for n, _ in attempts] == [1, 2] and attempts[0][1] == {}
    failure = json.loads(attempts[1][1]["failure.json"])
    assert failure["gate"] == "G2" and "test_ac02" in failure["problems"][0]


@pytest.mark.parametrize("limit", [0, 1, 3])
def test_the_loop_ends_at_the_spec_limit(f, limit):
    f.spec(limits={"fix_attempts": limit, "model_budget_usd": 25})
    for n in range(1, 7):
        f.say("build", {CODE: WRONG + f"# {n}\n"}, attempt=n)
    halted(f, "G2", "test_ac02")
    assert f.stages().count("build") == limit + 1


def test_a_blocked_review_returns_to_the_builder(f):
    f.say("code-review", {}, review(finding("data-loss", "nit")))
    f.say("build", {CODE: GOOD + "# fixed\n"}, attempt=2)
    assert f.run()["result"] == "ready"
    assert "data-loss" in f.asked[-2][2]["failure.json"].decode()


def test_g5_failure_returns_to_the_builder_too(f):
    f.say("build", {CODE: GOOD + "# again\n"}, attempt=2)
    answers = iter([Verdict("G5", ["smoke run failed"], fixable=True), Verdict("G5")])
    assert f.run(accept=lambda run: next(answers))["result"] == "ready"
    assert f.stages().count("build") == 2


# Halts -----------------------------------------------------------------------------------------------------------

def test_no_agent_runs_before_g0_passes(f):
    f.evidence["approvals"] = []
    halted(f, "G0", "no code owner")
    assert f.asked == []


@pytest.mark.parametrize("files,why", [
    ({"evals/tiny/test_total.py": TESTS.replace("assert load()([2, 2, 5]) == 7", "pass")}, "AC-02 already passes"),
    ({"evals/tiny/test_total.py": TESTS.split("def test_ac02")[0]}, "AC-02 has no test"),
    ({"evals/tiny/test_total.py": "import pipelines.tiny.total\n" + TESTS}, "could not run"),
    ({"evals/tiny/test_total.py": "import pytest\n@pytest.mark.skip\n" + TESTS.strip().replace("def load", "def test_ac01_s(): pass\ndef load")}, "could not run"),
], ids=["passes-on-nothing", "criterion-missing", "cannot-load", "skipped"])
def test_weak_tests_stop_the_run_before_any_plan(f, files, why):
    f.say("tests", {**files, "evals/tiny/measure.py": MEASURE})
    halted(f, "red", why)
    assert "plan" not in f.stages()


def test_the_test_author_cannot_touch_the_factorys_own_tests(f):
    """The export leaves such a file behind, so the patch never contains it; the applier would refuse it as well."""
    f.say("tests", {"evals/tiny/test_total.py": TESTS, "evals/tiny/measure.py": MEASURE, "evals/gates/test_factory.py": "pass\n"})
    out = f.run()
    assert run_git(f.repo, "show", f"{out['head']}:evals/gates/test_factory.py") == "x\n"


def test_an_unmapped_criterion_halts_at_g1(f):
    f.say("plan", {f"{CHANGE}/plan.md": doc({**PLAN, "criteria": {"AC-01": PLAN["criteria"]["AC-01"]}})})
    f.spec(limits={"fix_attempts": 0, "model_budget_usd": 25})
    halted(f, "G1", "AC-02 is not mapped")
    assert "plan-review" not in f.stages() and "build" not in f.stages()


def test_a_refused_plan_returns_with_the_findings_and_can_be_fixed(f):
    """The third live run stopped at the first refused plan."""
    f.say("plan-review", {}, review(finding("missing-answer", "minor"), files=[f"{CHANGE}/plan.md"]))
    f.say("plan", {f"{CHANGE}/plan.md": doc(PLAN, "revised\n")}, attempt=2)
    f.say("plan-review", {}, review(files=[f"{CHANGE}/plan.md"]), attempt=2)
    out = f.run()
    assert out["result"] == "ready", out
    assert f.stages() == ["tests", "plan", "plan-review", "plan", "plan-review", "build", "code-review"]
    assert "missing-answer" in f.asked[3][2]["failure.json"].decode() and f.asked[4][2] == {}, "the reviewer must judge afresh"
    assert [who for who, _ in commits(f.repo, f.head, out["head"], CHANGE)] == ["test-author", "builder", "builder", "builder"]


def test_a_plan_that_stays_refused_halts_before_any_build(f):
    for n in (1, 2, 3, 4, 5):
        f.say("plan", {f"{CHANGE}/plan.md": doc(PLAN, f"version {n}\n")}, attempt=n)
        f.say("plan-review", {}, review(finding("missing-answer", "minor"), files=[f"{CHANGE}/plan.md"]), attempt=n)
    halted(f, "G1b", "missing-answer")
    assert f.stages().count("plan") == 4 and "build" not in f.stages()


def test_an_elevated_run_stops_for_a_person(f):
    f.spec(risk_tier="elevated")
    out = halted(f, "G1b", "a person must review")
    assert out["needs"] == "plan approval" and "plan-review" not in f.stages()


@pytest.mark.parametrize("stage", ["tests", "plan", "build"])
def test_an_agent_that_says_it_is_blocked_halts_the_run(f, stage):
    f.say(stage, {CODE: GOOD}, {"status": "blocked", "message": "test_ac02 contradicts the spec"})
    halted(f, f"agent:{stage}", "contradicts the spec")


def test_a_malformed_review_halts_instead_of_blaming_the_builder(f):
    f.say("code-review", {}, {"looks": "good"})
    halted(f, "G4", "malformed")
    assert f.stages().count("build") == 1


def test_changed_locks_halt(f, monkeypatch):
    """The applier already refuses such a patch. This is the second look, in case it did not."""
    from gates import apply_patch
    real = apply_patch.build_commit

    def careless(repo, base, patch, mode, change, message):
        sha = real(repo, base, patch, mode, change, message)
        if mode != "build":
            return sha
        run_git(repo, "read-tree", sha)
        blob = run_git(repo, "hash-object", "-w", "--stdin", input="pass\n").strip()
        run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},evals/tiny/test_total.py")
        return run_git(repo, "commit-tree", run_git(repo, "write-tree").strip(), "-p", base, "-m", "m").strip()
    monkeypatch.setattr(apply_patch, "build_commit", careless)
    halted(f, "lock", "evals/ changed")


def test_an_agent_that_never_answers_uses_up_its_attempts(f):
    shutil.rmtree(f.recording / "build-1")
    halted(f, "build", "did not finish")


def test_an_unforeseen_error_is_a_halt(f):
    (f.repo / "REVIEW.md").write_text("nothing here\n")
    f.commit()
    halted(f, "internal", "frontmatter")


# The gates that run the pipeline ----------------------------------------------------------------------------------

def test_g3_holds_the_numbers_to_the_threshold(f):
    f.say("tests", {"evals/tiny/test_total.py": TESTS, "evals/tiny/measure.py": MEASURE.replace("1.0 if", "0.9 if")})
    f.spec(limits={"fix_attempts": 0, "model_budget_usd": 25})
    halted(f, "G3", "match_rate is 0.9")


@pytest.mark.parametrize("value", ["float('nan')", "None", "True", "'1.0'"])
def test_g3_refuses_a_number_that_is_not_one(f, value):
    f.say("tests", {"evals/tiny/test_total.py": TESTS, "evals/tiny/measure.py": MEASURE.replace("1.0 if", f"{value} if")})
    f.spec(limits={"fix_attempts": 0, "model_budget_usd": 25})
    halted(f, "G3", "not measured")


@pytest.mark.parametrize("code,why", [
    (GOOD + "import os\nos._exit(0)\n", "could not run"),
    (GOOD + "import socket\nsocket.create_connection(('1.1.1.1', 443), 3)\n", "test_ac01"),
    (GOOD + "open('evals/tiny/test_total.py', 'w').write('')\n", "Read-only file system"),
    ("import unittest\ndef total(rows):\n    raise unittest.SkipTest('not today')\n", "skipped"),
], ids=["quits", "network", "rewrites-tests", "skips-its-own-test"])
def test_hostile_pipeline_code_fails_g2(f, code, why):
    f.say("build", {CODE: code})
    f.spec(limits={"fix_attempts": 0, "model_budget_usd": 25})
    halted(f, "G2", why)


def test_personal_data_in_a_failure_never_reaches_the_builder_or_the_records(f):
    f.say("build", {CODE: "def total(rows):\n    raise ValueError('ZZ' + 'PII-M00042')\n"})
    f.say("build", {CODE: GOOD}, attempt=2)
    f.run()
    everything = "".join(p.read_text() for p in f.state.rglob("*.json")) + str(f.asked)
    assert "ValueError" in everything and "ZZPII" not in everything
