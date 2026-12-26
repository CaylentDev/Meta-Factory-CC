"""Decide whether a push to main starts a factory run, and collect the approval that G0 judges.

    python -m gates.start --before SHA --after SHA --out evidence.json      prints change=... and pull=... for the workflow

A run starts when a push brings a pipeline's spec to main with status ``approved``. The evidence is what GitHub recorded on
the pull request that brought it: who opened it, its last commit, and whose latest review approves which commit.
"""
import argparse
import json
import os
import re
import sys

from gates.github import Api
from gates.gitio import GitError, git
from gates.specdoc import SpecError, frontmatter, load_yaml

OWN = "changes/0001-golden-batch-elt"  # describes the factory itself, which is built by hand


class NoStart(ValueError):
    pass


def approved_change(repo, before: str, after: str) -> str | None:
    """The one change whose approved spec this push added or altered."""
    if not before.strip("0"):
        raise NoStart("the push has no earlier commit to compare with")
    found = []
    for name in git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AMT", before, after, "--", "changes").decode().splitlines():
        hit = re.fullmatch(r"(changes/[^/]+)/spec\.md", name)
        if hit and hit[1] != OWN:
            try:
                if load_yaml(frontmatter(git(repo, "show", f"{after}:{name}").decode())).get("status") == "approved":
                    found.append(hit[1])
            except (SpecError, GitError, ValueError, AttributeError) as exc:
                raise NoStart(f"{name} cannot be read: {exc}") from None
    if len(found) > 1:
        raise NoStart(f"one push approved {len(found)} specs, and a run builds one: {', '.join(found)}")
    return found[0] if found else None


def evidence(api, after: str) -> dict:
    """What GitHub recorded about the pull request that produced this commit."""
    pulls = [p for p in api.pages(f"commits/{after}/pulls") if p.get("merged_at") and p["base"]["ref"] == "main" and p["merge_commit_sha"] == after]
    if len(pulls) != 1:
        raise NoStart(f"{after} was not produced by merging one pull request into main")
    pull, latest = pulls[0], {}
    for review in api.pages(f"pulls/{pull['number']}/reviews"):  # oldest first
        if review.get("user") and review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[review["user"]["login"]] = review
    return {"pull": pull["number"], "author": pull["user"]["login"], "head_sha": pull["head"]["sha"],
            "approvals": [{"login": who, "commit_sha": r["commit_id"]} for who, r in latest.items() if r["state"] == "APPROVED"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--before", required=True)
    ap.add_argument("--after", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        change = approved_change(args.repo, args.before, args.after)
        if not change:
            print("change=")
            return 0
        found = evidence(Api(os.environ["GH_TOKEN"]), args.after)
    except NoStart as exc:
        print(f"no run: {exc}", file=sys.stderr)
        return 1
    with open(args.out, "w") as fh:
        json.dump(found, fh, indent=2)
    print(f"change={change}\npull={found['pull']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
