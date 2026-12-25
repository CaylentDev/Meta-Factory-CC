"""Record the git tree hashes of the locked folders, and check them again at every later gate.

    python -m gates.lock record --rev SHA --out lock.json
    python -m gates.lock verify --rev SHA --lock lock.json

The lock file is kept as a run artifact, outside the branch, so nothing on the branch can rewrite it.
"""
import argparse
import json
import sys

from gates.gitio import GitError, commit_sha, git

LOCKED = ("evals", "contracts")


def tree_hash(repo, rev: str, folder: str) -> str:
    entry = git(repo, "ls-tree", "-z", rev, "--", folder).decode()
    if not entry:
        raise GitError(f"{folder}/ does not exist at {rev}")
    mode, kind, sha = entry.split("\t")[0].split()
    if kind != "tree":
        raise GitError(f"{folder} is a {kind} with mode {mode}, not a folder")
    return sha


def record(repo, rev: str) -> dict:
    sha = commit_sha(repo, rev)
    return {"schema_version": "1.0", "commit": sha, "trees": {f: tree_hash(repo, sha, f) for f in LOCKED}}


def verify(repo, rev: str, lock: dict) -> list[str]:
    """Differences between the lock and ``rev``. An empty list means the lock holds."""
    trees = lock.get("trees", {})
    problems = [f"lock file has no hash for {f}/" for f in LOCKED if f not in trees]
    sha = commit_sha(repo, rev)
    for folder in LOCKED:
        try:
            now = tree_hash(repo, sha, folder)
        except GitError as exc:
            problems.append(str(exc))
            continue
        if folder in trees and now != trees[folder]:
            problems.append(f"{folder}/ changed: locked {trees[folder][:12]}, found {now[:12]}")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["record", "verify"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--rev", required=True)
    ap.add_argument("--out")
    ap.add_argument("--lock")
    args = ap.parse_args(argv)
    try:
        if args.action == "record":
            text = json.dumps(record(args.repo, args.rev), indent=2) + "\n"
            if args.out:
                with open(args.out, "w") as fh:
                    fh.write(text)
            else:
                print(text, end="")
            return 0
        if not args.lock:
            ap.error("verify needs --lock")
        with open(args.lock) as fh:
            problems = verify(args.repo, args.rev, json.load(fh))
    except (GitError, OSError, ValueError, AttributeError) as exc:
        problems = [str(exc)]
    for line in problems:
        print(f"lock: {line}", file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
