"""Turn a reviewer agent's message into a verdict.

The reviewer may be wrong, careless or misled by what it read, so nothing here takes its word for how serious a finding
is, and a review that does not cover the change counts as no review.
"""
import json

from jsonschema import Draft202012Validator

from gates.gitio import git
from gates.specdoc import SCHEMAS, SpecError, frontmatter, load_yaml
from gates.verdict import Verdict

ORDER = ("nit", "minor", "major", "blocker")
REVIEW = Draft202012Validator(json.loads((SCHEMAS / "review.schema.json").read_text()))


def _types(text: str, name: str) -> dict[str, str]:
    data = load_yaml(frontmatter(text))
    try:
        found = {t["id"]: t["minimum"] for t in data["finding_types"]}
        if len(found) != len(data["finding_types"]) or not set(found.values()) <= set(ORDER):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise SpecError([f"{name} has an invalid list of finding types"]) from None
    return found


def rubric(repo, rev: str) -> dict[str, str]:
    """Finding type -> minimum severity, with local additions. Read from a commit the change cannot alter."""
    minimums = _types(git(repo, "show", f"{rev}:REVIEW.md").decode(), "REVIEW.md")
    if git(repo, "ls-tree", rev, "--", "REVIEW.local.md"):
        for kind, level in _types(git(repo, "show", f"{rev}:REVIEW.local.md").decode(), "REVIEW.local.md").items():
            if kind in minimums and ORDER.index(level) < ORDER.index(minimums[kind]):
                raise SpecError([f"REVIEW.local.md lowers {kind} from {minimums[kind]} to {level}"])
            minimums[kind] = level
    return minimums


def judge(gate: str, answer, minimums: dict[str, str], must_cover: set[str]) -> Verdict:
    """Blocks on any blocker after minimum severities, on malformed output, and on files nobody looked at."""
    errors = [f"{'/'.join(map(str, e.path)) or '(root)'}: {e.message[:200]}" for e in REVIEW.iter_errors(answer)]
    if errors:
        return Verdict(gate, [f"the review is malformed: {e}" for e in errors])
    unread = sorted(must_cover - set(answer["files_reviewed"]))
    if unread:
        return Verdict(gate, [f"the review does not cover {f}" for f in unread])
    findings, problems = [], []
    for finding in answer["findings"]:
        known = finding["type"] in minimums
        level = max(finding["severity"], minimums.get(finding["type"], "blocker"), key=ORDER.index)
        findings.append({**finding, "reported": finding["severity"], "severity": level})
        if level == "blocker":
            kind = finding["type"] if known else f"unknown type {finding['type'][:40]!r}"
            problems.append(f"{kind} at {finding['file']}:{finding['line']}: {finding['message']}")
    return Verdict(gate, problems, fixable=True, details={"findings": findings, "summary": answer["summary"]})
