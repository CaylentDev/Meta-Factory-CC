"""One factory run, from an approved spec to a change that is ready for staging, or a halt.

    python -m gates.factory --repo . --change changes/<id> --base SHA --evidence approval.json --state DIR --adapter replay --recording DIR

    G0 -> tests -> lock -> red -> [ plan -> G1 -> G1b ] -> [ build -> G2 -> G3 -> G4 ] -> ready
                                                         ^------ at most limits.fix_attempts returns

Every step's verdict is appended to DIR/run.json. A halt writes DIR/halt.json for a person. Nothing here loosens a gate
to continue, and nothing here pushes: the result is a commit that no branch points to yet.
"""
import argparse
import json
import sys
from pathlib import Path

from gates import apply_patch, g0, g1, lock, review, run_agent, staging, static_checks, testrun
from gates.gitio import GitError, commit_sha, git
from gates.redact import redact_json
from gates.specdoc import SpecError
from gates.verdict import Verdict

SCHEMA = {"tests": "author", "plan": "author", "build": "author", "plan-review": "review", "code-review": "review"}
LABEL = "needs-human"


class Halt(Exception):
    def __init__(self, step: str, problems: list[str], needs: str = "a person to look at this run"):
        self.step, self.problems, self.needs = step, problems, needs
        super().__init__(f"{step}: {problems}")


class Run:
    def __init__(self, repo, change: str, base: str, state, agent, accept=None):
        """``agent(stage, base, out, attempt, inputs, schema)`` runs one agent. ``accept(run)`` is G5, added by the deploy step."""
        self.repo, self.change, self.base = repo, change.rstrip("/"), commit_sha(repo, base)
        self.state, self.agent, self.accept = Path(state), agent, accept
        self.state.mkdir(parents=True, exist_ok=True)
        self.head, self.spec, self.lock, self.expected, self.steps = self.base, None, None, [], []

    # Bookkeeping ------------------------------------------------------------------------------------------------

    def record(self, step: str, result: str, **more):
        self.steps.append(redact_json({"step": step, "result": result, "head": self.head, **more})[0])
        summary = {"schema_version": "1.0", "change": self.change, "base": self.base, "head": self.head, "steps": self.steps}
        (self.state / "run.json").write_text(json.dumps(summary, indent=2) + "\n")

    def gate(self, verdict: Verdict, attempt: int | None = None) -> Verdict:
        self.record(verdict.gate, "pass" if verdict.passed else "fail", problems=verdict.problems, details=verdict.details,
                    **({"attempt": attempt} if attempt else {}))
        return verdict

    def must(self, verdict: Verdict):
        if not self.gate(verdict).passed:
            raise Halt(verdict.gate, verdict.problems, verdict.details.get("needs", "a person to look at this run"))

    # Agents -----------------------------------------------------------------------------------------------------

    def ask(self, stage: str, attempt: int = 1, inputs=()) -> tuple[dict | None, bytes]:
        """The agent's structured message, or None if it failed, and its patch."""
        out = self.state / f"{stage}-{attempt}"
        schema = (run_agent.paths.ROOT / f"schemas/{SCHEMA[stage]}.schema.json").read_text()
        result = self.agent(stage=stage, base=self.head, out=out, attempt=attempt, inputs=list(inputs), schema=schema)
        self.record(f"agent:{stage}", result["status"], attempt=attempt, reason=result.get("reason"))
        if result["status"] != "ok":
            # For the workflow's log. The issue that a halt opens names the step only, not what an agent or its tools said.
            print(f"{stage} agent, attempt {attempt}: {json.dumps(result.get('reason'))}", file=sys.stderr)
            return None, b""
        said = json.loads((out / "output.json").read_text()).get("structured")
        patch = out / "agent.patch"
        return said, patch.read_bytes() if patch.exists() else b""

    def write(self, stage: str, message: str, attempt: int = 1, inputs=()) -> list[str]:
        """Let an agent write, and move the head to its change if the applier accepts it. Returns why not, if not."""
        said, patch = self.ask(stage, attempt, inputs)
        if said is None:
            return [f"the {stage} agent did not finish"]
        if said.get("status") == "blocked":
            raise Halt(f"agent:{stage}", [str(said.get("message"))], "a person to settle this, usually by amending the spec")
        if said.get("status") != "done":
            return [f"the {stage} agent's final message is malformed"]
        try:
            self.head = apply_patch.build_commit(self.repo, self.head, patch, stage, self.change, message)
        except apply_patch.Rejected as exc:
            self.record("apply", "fail", stage=stage, problems=exc.problems)
            return exc.problems
        self.record("apply", "pass", stage=stage)
        return []

    # The run ----------------------------------------------------------------------------------------------------

    def execute(self, evidence: dict) -> dict:
        try:
            self.prepare(evidence)
            self.build()
        except Halt as halt:
            return self.halted(halt)
        except (GitError, SpecError, testrun.RunFailed, OSError, ValueError, KeyError, TypeError) as exc:
            # Anything unforeseen stops the run. It must never read as a pass.
            return self.halted(Halt("internal", [f"{type(exc).__name__}: {exc}"]))
        self.record("ready", "pass")
        return {"result": "ready", "head": self.head}

    def halted(self, halt: Halt) -> dict:
        self.record("halt", "halt", at=halt.step, problems=halt.problems)
        note = {"result": "halt", "at": halt.step, "problems": halt.problems, "needs": halt.needs, "label": LABEL, "change": self.change, "head": self.head}
        note = redact_json(note)[0]
        (self.state / "halt.json").write_text(json.dumps(note, indent=2) + "\n")
        return note

    def prepare(self, evidence: dict):
        verdict, self.spec = g0.check(self.repo, self.base, self.change, evidence)
        self.must(verdict)
        self.rubric = review.rubric(self.repo, self.base)

        problems = self.write("tests", f"Tests and contracts for {self.spec['id']}")
        if problems:
            raise Halt("tests", problems)
        self.lock = lock.record(self.repo, self.head)
        (self.state / "lock.json").write_text(json.dumps(self.lock, indent=2) + "\n")
        results = testrun.run_tests(self.repo, self.head, self.change)
        self.must(testrun.red(self.spec, results))
        self.expected = sorted(results)

        self.attempts("plan", f"Plan for {self.spec['id']}", self.judge_plan)
        self.planned = self.head

    def judge_plan(self, attempt: int) -> Verdict:
        """G1, then G1b from a reviewer that has not seen earlier plans or reviews."""
        verdict = self.gate(g1.scope(self.repo, self.head, self.change, self.spec), attempt)
        if verdict.passed:
            answer = self.ask("plan-review", attempt)[0] if g1.route(self.spec["risk_tier"]) == "agent" else None
            verdict = self.gate(g1.reviewed(self.spec, self.change, answer, self.rubric), attempt)
        return verdict

    def build(self):
        self.attempts("build", f"Build {self.spec['id']}", self.judge)

    def attempts(self, stage: str, message: str, judge):
        """Let the Builder write until ``judge`` passes it, telling it each time why the last attempt was refused."""
        failure = None
        for attempt in range(1, self.spec["limits"]["fix_attempts"] + 2):
            inputs = [("failure.json", json.dumps(failure, indent=2).encode())] if failure else []
            problems = self.write(stage, f"{message} (attempt {attempt})", attempt, inputs)
            verdict = Verdict(stage, problems, fixable=True) if problems else judge(attempt)
            if verdict.passed:
                return
            if not verdict.fixable:
                raise Halt(verdict.gate, verdict.problems, verdict.details.get("needs", "a person to look at this run"))
            failure = {"gate": verdict.gate, "problems": verdict.problems}
        raise Halt(failure["gate"], failure["problems"], f"a person: {attempt} attempts did not pass")

    def held(self) -> Verdict:
        """The locked folders are still the ones the Test Author wrote. If not, another attempt is no remedy."""
        return Verdict("lock", lock.verify(self.repo, self.head, self.lock))

    def judge(self, attempt: int) -> Verdict:
        """G2 to G5 for the current head. Returns the first verdict that failed, or the last one."""
        steps = [self.held, self.g2, self.held, self.g3, self.held, lambda: self.g4(attempt)]
        if self.accept:
            steps += [self.held, lambda: self.accept(self)]
        for step in steps:
            verdict = self.gate(step(), attempt)
            if not verdict.passed:
                return verdict
        return verdict

    def g2(self) -> Verdict:
        try:
            return testrun.green(self.expected, testrun.run_tests(self.repo, self.head, self.change))
        except testrun.RunFailed as exc:
            return Verdict("G2", [f"the tests could not run: {exc}"], fixable=True)

    def g3(self) -> Verdict:
        return testrun.measure(self.repo, self.head, self.change, self.spec)

    def g4(self, attempt: int) -> Verdict:
        problems = static_checks.check(self.repo, self.planned, self.head)
        if problems:
            return Verdict("G4", problems, fixable=True, details={"by": "static checks"})
        diff = git(self.repo, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", self.planned, self.head)
        answer, _ = self.ask("code-review", attempt, [("change.diff", diff)])
        # A deleted file cannot be opened, so the reviewer answers only for files that exist.
        return review.judge("G4", answer, self.rubric, set(static_checks.changed_files(self.repo, self.planned, self.head, "ACMT")))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--change", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--evidence", required=True, help="JSON file with the spec's approval, as g0.py describes it")
    ap.add_argument("--state", required=True)
    ap.add_argument("--adapter", choices=["claude", "replay"], required=True)
    ap.add_argument("--recording")
    ap.add_argument("--socket")
    ap.add_argument("--hide", action="append", default=[])
    ap.add_argument("--staging", action="store_true", help="deploy to a throwaway cluster and judge it (G5)")
    args = ap.parse_args(argv)
    if (args.adapter == "claude") != bool(args.socket) or (args.adapter == "replay") != bool(args.recording):
        ap.error("claude needs --socket, replay needs --recording")

    def agent(**kw):
        return run_agent.run(args.repo, change=args.change, adapter=args.adapter, recording=args.recording, socket=args.socket,
                             hide=[Path(args.state).resolve(), *args.hide], **kw)
    accept = staging.Staging(args.state, save=True).accept if args.staging else None
    outcome = Run(args.repo, args.change, args.base, args.state, agent, accept).execute(json.loads(Path(args.evidence).read_text()))
    print(json.dumps(outcome, indent=2))
    return 0 if outcome["result"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
