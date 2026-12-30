"""Open the pull request that asks a person to approve a draft spec. Merging it is what starts the factory.

    python -m gates.propose --change changes/<id> --branch NAME

A bot opens it because GitHub does not let anyone approve their own pull request. It opens as a draft, which GitHub does not
let anyone merge, because a spec merged before its approval stops at G0.
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

from gates import apply_patch, paths
from gates.github import Api, ApiError
from gates.gitio import GitError, commit_sha, git
from gates.specdoc import SpecError, load_spec


def approve_text(text: str) -> str:
    """The same document with ``status: draft`` set to ``approved``, and nothing else changed."""
    lines = text.split("\n")
    hits = [i for i, line in enumerate(lines) if line == "status: draft"]
    if len(hits) != 1:
        raise ValueError(f"expected one 'status: draft' line, found {len(hits)}")
    lines[hits[0]] = "status: approved"
    return "\n".join(lines)


def commit(repo, base: str, change: str) -> str:
    """A commit on top of base that marks the spec approved. Goes through the patch applier like every other bot commit."""
    paths.slug(change)
    with tempfile.TemporaryDirectory() as scratch:
        folder, index = Path(scratch, change.rsplit("/", 1)[-1]), {"GIT_INDEX_FILE": f"{scratch}/index"}
        folder.mkdir()
        git(repo, "read-tree", base, env=index)
        for name in ("spec.md", "spec.yaml"):
            text = approve_text(git(repo, "show", f"{base}:{change}/{name}").decode())
            (folder / name).write_text(text)
            blob = git(repo, "hash-object", "-w", "--stdin", stdin=text.encode()).decode().strip()
            git(repo, "update-index", "--cacheinfo", f"100644,{blob},{change}/{name}", env=index)
        load_spec(folder)  # refuses to propose a spec that G0 would refuse
        patch = git(repo, "diff", "--cached", "--binary", "--full-index", "--no-ext-diff", base, env=index)
    return apply_patch.build_commit(repo, base, patch, "spec", change, f"Propose {change.removeprefix('changes/')} for approval")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--change", required=True)
    ap.add_argument("--branch", required=True)
    args = ap.parse_args(argv)
    try:
        api = Api(os.environ["GH_TOKEN"])
        api.push(args.repo, commit(args.repo, commit_sha(args.repo, "HEAD"), args.change), args.branch)
        name = args.change.removeprefix("changes/")
        pull = api.call("POST", "pulls", {"title": f"Approve spec {name}", "head": args.branch, "base": "main", "draft": True, "body":
                        f"**Approving and merging this starts a factory run and spends model budget.**\n\nIt marks [`{args.change}/spec.md`]"
                        f"(https://github.com/{api.repository}/blob/main/{args.change}/spec.md) approved and changes nothing else. Read the spec before you approve.\n\n"
                        "It opens as a draft so that it cannot be merged before it is approved: the factory refuses a spec that was merged without an "
                        "approving review. Approve it first, then mark it ready and merge.\n"})
        print(f"pull request {pull['number']}")
        return 0
    except (apply_patch.Rejected, SpecError, ApiError, GitError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
