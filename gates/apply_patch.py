"""Turn an agent's patch into a commit, only if every change it makes is in scope.

    python -m gates.apply_patch --base SHA --patch agent.patch --mode build --change changes/<id> --message MSG

This is the boundary the factory relies on. The agent has no GitHub token; a separate job runs this program and
pushes its result. The patch text is never trusted: it is applied to a scratch index, and the resulting tree is
compared with the base tree. Renames therefore show up as a delete and an add, and both must be in scope.
"""
import argparse
import os
import sys
import tempfile

from gates import paths
from gates.gitio import GitError, commit_sha, git
from gates.specdoc import SpecError, frontmatter, load_yaml

MAX_PATCH_BYTES = 2_000_000
MAX_FILES = 200
REGULAR = "100644"
ABSENT = "000000"

BOT = {
    "build": ("factory-builder[bot]", "factory-builder@users.noreply.github.com"),
    "plan": ("factory-builder[bot]", "factory-builder@users.noreply.github.com"),
    "spec": ("factory-builder[bot]", "factory-builder@users.noreply.github.com"),
    "tests": ("factory-test-author[bot]", "factory-test-author@users.noreply.github.com"),
}


class Rejected(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


def scope(repo, base: str, mode: str, change: str) -> tuple[list[str], list[str]]:
    """(allowed, protected) patterns for a mode. The spec is read from the base commit, never from the patch."""
    change = change.rstrip("/")
    if paths.problem(change) or not change.startswith("changes/") or change.count("/") != 1:
        raise Rejected([f"{change!r} is not a change folder"])
    if mode == "spec":
        return [f"{change}/**"], []
    if mode == "plan":
        return [f"{change}/plan.md"], []
    if mode == "tests":
        # Only this pipeline's tests: evals/ also holds the tests of the factory itself.
        return [f"evals/{paths.slug(change)}/**", "contracts/**"], []
    spec = load_yaml(frontmatter(git(repo, "show", f"{base}:{change}/spec.md").decode()))
    return spec["allowed_paths"], paths.baseline() + spec["protected_paths"]


def changed(repo, old_tree: str, new_tree: str):
    """(old mode, new mode, path) for every difference, with rename detection off."""
    raw = git(repo, "diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-ext-diff", old_tree, new_tree)
    fields = raw.split(b"\0")[:-1]
    for meta, name in zip(fields[::2], fields[1::2]):
        old_mode, new_mode = meta.decode().lstrip(":").split()[:2]
        yield old_mode, new_mode, name.decode("utf-8", errors="surrogateescape")


def check(changes, allowed, protected) -> list[str]:
    problems = []
    for old_mode, new_mode, path in changes:
        shown = path.encode("unicode_escape", errors="backslashreplace").decode()
        unsafe = paths.problem(path) if path.isprintable() else "contains control or invisible characters"
        if unsafe:
            problems.append(f"{shown}: {unsafe}")
            continue
        hit = paths.match_any(path, protected)
        if hit:
            problems.append(f"{shown}: protected by {hit}")
            continue
        if not any(paths.matches(path, a) and _same_case(path, a) for a in allowed):
            problems.append(f"{shown}: outside the allowed paths")
        for mode in (old_mode, new_mode):
            if mode not in (REGULAR, ABSENT):
                problems.append(f"{shown}: file mode {mode} is not a regular file")
    return problems


def _same_case(path: str, pattern: str) -> bool:
    """Protection folds case so it catches more; permission is exact so it grants less."""
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return path == pattern


def build_commit(repo, base: str, patch: bytes, mode: str, change: str, message: str) -> str:
    """Validate ``patch`` against ``base`` and return the new commit's SHA. No ref or working file is touched."""
    if not patch.strip():
        raise Rejected(["patch is empty"])
    if len(patch) > MAX_PATCH_BYTES:
        raise Rejected([f"patch is {len(patch)} bytes; the limit is {MAX_PATCH_BYTES}"])
    base = commit_sha(repo, base)
    allowed, protected = scope(repo, base, mode, change)
    with tempfile.TemporaryDirectory() as scratch:
        env = {"GIT_INDEX_FILE": os.path.join(scratch, "index")}
        git(repo, "read-tree", base, env=env)
        try:
            git(repo, "apply", "--cached", "--whitespace=nowarn", "-", stdin=patch, env=env)
        except GitError as exc:
            raise Rejected([f"patch does not apply: {exc}"]) from exc
        tree = git(repo, "write-tree", env=env).decode().strip()
    changes = list(changed(repo, f"{base}^{{tree}}", tree))
    if not changes:
        raise Rejected(["patch changes nothing"])
    if len(changes) > MAX_FILES:
        raise Rejected([f"patch changes {len(changes)} files; the limit is {MAX_FILES}"])
    problems = check(changes, allowed, protected)
    if problems:
        raise Rejected(problems)
    name, email = BOT[mode]
    who = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
    return git(repo, "commit-tree", tree, "-p", base, "-F", "-", stdin=message.encode(), env=who).decode().strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", required=True)
    ap.add_argument("--patch", required=True)
    ap.add_argument("--mode", choices=sorted(BOT), required=True)
    ap.add_argument("--change", required=True)
    ap.add_argument("--message", required=True)
    args = ap.parse_args(argv)
    try:
        with open(args.patch, "rb") as fh:
            patch = fh.read(MAX_PATCH_BYTES + 1)
        print(build_commit(args.repo, args.base, patch, args.mode, args.change, args.message))
        return 0
    except (Rejected, SpecError) as exc:
        for line in exc.problems:
            print(f"rejected: {line}", file=sys.stderr)
    except (GitError, OSError, KeyError, ValueError) as exc:
        print(f"rejected: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
