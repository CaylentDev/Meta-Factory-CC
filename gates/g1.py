"""G1: the plan stays in scope and accounts for every criterion. G1b: someone other than its author reviewed it."""
import ast
import json
import re

from jsonschema import Draft202012Validator

from gates import paths, review
from gates.gitio import GitError, git
from gates.specdoc import SCHEMAS, SpecError, frontmatter, load_yaml
from gates.verdict import Verdict

PLAN = Draft202012Validator(json.loads((SCHEMAS / "plan.schema.json").read_text()))


def tests_at(repo, rev: str, change: str) -> set[str]:
    """Every ``file.py::test_name`` in the pipeline's evals, read from the code without running it."""
    found, folder = set(), f"evals/{paths.slug(change)}"
    for name in git(repo, "ls-tree", "-r", "-z", "--name-only", rev, "--", folder).decode().split("\0"):
        if name.endswith(".py"):
            for node in ast.walk(ast.parse(git(repo, "show", f"{rev}:{name}"))):
                if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                    found.add(f"{name}::{node.name}")
    return found


def criterion_of(test: str) -> str | None:
    """evals/x/test_a.py::test_ac07_rerun -> AC-07"""
    found = re.search(r"::(?:.*::)?test_ac(\d{2})(?:_|$|\[)", test)
    return f"AC-{found[1]}" if found else None


def scope(repo, rev: str, change: str, spec: dict) -> Verdict:
    verdict = Verdict("G1")
    say = verdict.problems.append
    try:
        plan = load_yaml(frontmatter(git(repo, "show", f"{rev}:{change}/plan.md").decode()))
        known = tests_at(repo, rev, change)
    except SpecError as exc:
        verdict.problems += exc.problems
        return verdict
    except (GitError, UnicodeDecodeError, SyntaxError) as exc:
        say(f"the plan or the tests could not be read: {exc}")
        return verdict
    verdict.problems += [f"plan {'/'.join(map(str, e.path)) or '(root)'}: {e.message}" for e in PLAN.iter_errors(plan)]
    if verdict.problems:
        return verdict
    if plan["spec_id"] != spec["id"]:
        say(f"the plan is for {plan['spec_id']}, not {spec['id']}")
    protected = paths.baseline() + spec["protected_paths"]
    for path in plan["paths"]:
        bare = path.removesuffix("/**")
        hit = next((p for p in protected if paths.overlap(path, p)), None)
        if paths.problem(bare):
            say(f"path {path!r} {paths.problem(bare)}")
        elif hit:
            say(f"path {path!r} overlaps protected path {hit!r}")
        elif not any(paths.within(path, a) for a in spec["allowed_paths"]):
            say(f"path {path!r} is outside the spec's allowed paths")
    wanted = {c["id"] for c in spec["acceptance_criteria"]}
    for missing in sorted(wanted - set(plan["criteria"])):
        say(f"{missing} is not mapped to a test")
    for extra in sorted(set(plan["criteria"]) - wanted):
        say(f"{extra} is not in the spec")
    for criterion, tests in sorted(plan["criteria"].items()):
        for test in tests:
            if test not in known:
                say(f"{criterion} is mapped to {test}, which does not exist")
            elif criterion_of(test) != criterion:
                say(f"{criterion} is mapped to {test}, which tests something else")
    return verdict


def route(tier: str) -> str:
    """Who reviews a plan. Anything but the lowest tier, an unknown one included, needs a person."""
    return "agent" if tier == "standard" else "person"


def reviewed(spec: dict, change: str, answer, rubric: dict) -> Verdict:
    """G1b. ``answer`` is the reviewer agent's structured message, or None if none was asked."""
    if route(spec["risk_tier"]) == "person":
        return Verdict("G1b", [f"a person must review this plan, because its risk tier is {spec['risk_tier']}"], details={"needs": "plan approval"})
    verdict = review.judge("G1b", answer, rubric, {f"{change}/plan.md"})
    verdict.fixable = False  # a refused plan goes to a person, not to another attempt
    return verdict
