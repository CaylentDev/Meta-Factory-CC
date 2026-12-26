"""Rule checks on a finished change. They run before the reviewer, because a rule cannot be talked out of a finding."""
import re

from gates.gitio import git
from gates.redact import redact

SECRETS = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{30,}|\bsk-ant-[\w-]{10,}"
                     r"|\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.|(?i:\b(?:password|secret|api_?key|token)\b\s*[:=]\s*[\"'][^\"'{}$\s]{8,}[\"'])")
KNOWS_TESTS = re.compile(r"\bevals[/.]|PYTEST_|\bpytest\b|answer_key|\bsys\.modules\b")
STAGE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.I)


def unpinned(dockerfile: str) -> list[str]:
    """Base images not pinned by digest. Earlier stages of the same file and `scratch` are fine."""
    stages, bad = {"scratch"}, []
    for line in dockerfile.replace("\\\n", " ").splitlines():
        found = STAGE.match(line)
        if found:
            if found[1].lower() not in stages and not re.search(r"@sha256:[0-9a-f]{64}$", found[1]):
                bad.append(found[1])
            stages.add((found[2] or "").lower())
        elif re.match(r"\s*FROM\b", line, re.I):
            bad.append(line.strip())
    return bad


def check(repo, base: str, head: str) -> list[str]:
    """Problems in the files that differ between two commits."""
    problems = []
    for name in changed_files(repo, base, head, "ACMT"):
        raw = git(repo, "show", f"{head}:{name}")
        if b"\0" in raw:
            problems.append(f"{name}: binary file")
            continue
        text = raw.decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if SECRETS.search(line):
                problems.append(f"{name}:{number}: looks like a credential")
            if redact(line)[1]:
                problems.append(f"{name}:{number}: contains an identifier")
            if KNOWS_TESTS.search(line) and not name.startswith("tests/"):
                problems.append(f"{name}:{number}: pipeline code refers to the tests")
        if name.rsplit("/", 1)[-1].lower().startswith("dockerfile") or name.lower().endswith(".dockerfile"):
            problems += [f"{name}: base image {image!r} is not pinned by digest" for image in unpinned(text)]
    return problems


def changed_files(repo, base: str, head: str, kinds: str = "ACDMT") -> list[str]:
    out = git(repo, "diff", "--name-only", "-z", "--no-renames", f"--diff-filter={kinds}", base, head).decode("utf-8", errors="surrogateescape")
    return out.split("\0")[:-1]
