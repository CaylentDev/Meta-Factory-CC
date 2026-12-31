"""A pipeline small enough to run the whole factory on in seconds, with recorded agents that can each be made to misbehave."""
import json
import subprocess

import yaml
from conftest import CHANGE as SAMPLE
from conftest import ROOT, run_git

from gates import factory, run_agent

CHANGE = "changes/0007-tiny"
CODE = "pipelines/tiny/total.py"

TESTS = '''
def load():
    from pipelines.tiny.total import total
    return total


def test_ac01_adds_the_rows():
    assert load()([1, 2, 3]) == 6


def test_ac02_counts_a_repeated_row_once():
    assert load()([2, 2, 5]) == 7
'''
MEASURE = '''
import json, sys
from pipelines.tiny.total import total
json.dump({"match_rate": 1.0 if total([1, 1]) == 1 else 0.5}, open(sys.argv[2], "w"))
'''
GOOD = "def total(rows):\n    return sum(set(rows))\n"
WRONG = "def total(rows):\n    return sum(rows)\n"
DESIGN = {k: f"The answer about {k} is written out here in a full sentence." for k in ("reruns", "partitions", "backfill", "late_data", "failures")}
PLAN = {"schema_version": "1.0", "spec_id": "0007-tiny", "paths": ["pipelines/tiny/**"], "design": DESIGN,
        "criteria": {"AC-01": ["evals/tiny/test_total.py::test_ac01_adds_the_rows"], "AC-02": ["evals/tiny/test_total.py::test_ac02_counts_a_repeated_row_once"]}}
DONE = {"status": "done", "message": "done"}


def doc(block, body="text\n"):
    return f"---\n{yaml.safe_dump(block, sort_keys=False)}---\n\n{body}"


def tiny_spec(**changes):
    spec = yaml.safe_load((ROOT / SAMPLE / "spec.yaml").read_text())
    spec.update(id="0007-tiny", title="Tiny", status="approved", allowed_paths=["pipelines/tiny/**", "tests/unit/**"],
                evals=[{"id": "match_rate", "metric": "share", "op": ">=", "threshold": 0.98}],
                acceptance_criteria=[{"id": "AC-01", "text": "adds"}, {"id": "AC-02", "text": "once"}])
    return {**spec, **changes}


def review(*findings, files=(CODE,)):
    return {"files_reviewed": list(files), "summary": "read it all", "findings": list(findings)}


def finding(kind="clarity", severity="nit"):
    return {"type": kind, "severity": severity, "file": CODE, "line": 1, "message": "something"}


class Factory:
    """Holds one recording per stage and attempt: (files, structured message)."""

    def __init__(self, tmp_path):
        self.repo, self.recording, self.state, self.tmp = tmp_path / "repo", tmp_path / "recording", tmp_path / "state", tmp_path
        for f in ("contracts/c.yaml", "evals/gates/test_factory.py", "README.md"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / f).write_text("x\n")
        for f in ("REVIEW.md", "factory-manifest.yaml"):
            (self.repo / f).write_text((ROOT / f).read_text())
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        run_git(self.repo, "config", "user.name", "t")
        run_git(self.repo, "config", "user.email", "t@example.invalid")
        self.spec()
        self.say("tests", {"evals/tiny/test_total.py": TESTS, "evals/tiny/measure.py": MEASURE})
        self.say("plan", {f"{CHANGE}/plan.md": doc(PLAN)})
        self.say("plan-review", {}, review(files=[f"{CHANGE}/plan.md"]))
        self.say("build", {CODE: GOOD})
        for attempt in range(1, 5):
            self.say("code-review", {}, review(), attempt)

    def spec(self, **changes):
        text = doc(tiny_spec(**changes))
        folder = self.repo / CHANGE
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "spec.md").write_text(text)
        (folder / "spec.yaml").write_text(text.split("---\n")[1])
        self.commit()

    def commit(self):
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-q", "--allow-empty", "-m", "main")
        self.head = run_git(self.repo, "rev-parse", "HEAD").strip()
        self.evidence = {"author": "factory-builder[bot]", "head_sha": self.head, "approvals": [{"login": "BreakthruDevelopment", "commit_sha": self.head}]}

    def say(self, stage, files, structured=DONE, attempt=1):
        folder = self.recording / f"{stage}-{attempt}"
        subprocess.run(["rm", "-rf", str(folder)], check=True)
        for name, text in files.items():
            (folder / "files" / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / "files" / name).write_text(text)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "output.json").write_text(json.dumps({"message": "", "structured": structured}))

    def run(self, **kw):
        self.asked = []

        def agent(**call):
            self.asked.append((call["stage"], call["attempt"], dict(call["inputs"])))
            return run_agent.run(self.repo, change=CHANGE, adapter="replay", recording=self.recording, **call)
        self.last = factory.Run(self.repo, CHANGE, "HEAD", self.state, agent, **kw)
        return self.last.execute(self.evidence)

    def stages(self):
        return [stage for stage, _, _ in self.asked]
