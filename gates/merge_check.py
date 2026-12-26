"""The required check on every pull request: pipeline code merges only if a factory run accepted that exact commit.

    python -m gates.merge_check --pull N

Runs from main with a read-only token and reads the pull request through the API. It never checks out the pull request, so
the pull request cannot change how it is judged.
"""
import argparse
import os
import sys

from gates import paths
from gates.github import Api, ApiError, bot
from gates.publish import CONTEXT

BUILT = ["pipelines/**", "tests/unit/**", "contracts/**"]
SPEC_ONLY = ["changes/**"]
RECORDER = "github-actions[bot]"
MAX_FILES = 3000  # GitHub lists no more


def judge(author: str, files: list[str], statuses: list[dict]) -> list[str]:
    """Why the pull request may not merge yet. ``statuses`` is newest first, as GitHub lists them."""
    if not files or len(files) >= MAX_FILES:
        return ["the list of changed files is empty or cut off"]
    from_factory = author in {bot("test-author"), bot("builder")}
    if not any(paths.match_any(f, BUILT) for f in files):
        if not from_factory or all(paths.match_any(f, SPEC_ONLY) for f in files):
            return []  # a person's change to the factory, or a proposed spec
    mine = [s for s in statuses if s["context"] == CONTEXT and (s.get("creator") or {}).get("login") == RECORDER]
    if not mine or mine[0]["state"] != "success":
        return [f"no factory run accepted this commit ({CONTEXT})"]
    return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pull", type=int, required=True)
    args = ap.parse_args(argv)
    api = Api(os.environ["GH_TOKEN"])
    try:
        pull = api.call("GET", f"pulls/{args.pull}")
        found = api.pages(f"pulls/{args.pull}/files")
        files = [name for f in found for name in (f["filename"], f.get("previous_filename")) if name]
        problems = judge(pull["user"]["login"], files, api.pages(f"commits/{pull['head']['sha']}/statuses"))
    except (ApiError, KeyError, TypeError) as exc:
        problems = [f"the pull request could not be read: {exc}"]
    for p in problems:
        print(f"refused: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
