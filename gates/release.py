"""Decide whether a merge may go to production, and who said so.

    python -m gates.release find  --sha SHA                 which factory run accepted what this merge brought in
    python -m gates.release check --sha SHA --state DIR     its files are genuine, and main still holds what was accepted
    python -m gates.release gate                            production really waits for a release manager
    python -m gates.release approved --run ID               a release manager approved this very run
    python -m gates.release report --state DIR --url URL    open an issue about a release that did not go through

GitHub creates an environment that does not exist, without any protection, the first time a job names it. ``gate`` runs before
that job and ``approved`` inside it, so a missing or weakened setting stops the release instead of letting it through.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

from gates import paths, publish
from gates.g0 import PEOPLE
from gates.github import Api, ApiError
from gates.gitio import GitError, git
from gates.merge_check import RECORDER
from gates.redact import redact
from gates.specdoc import load_manifest

ENVIRONMENT = "production"
RUN_WORKFLOW = ".github/workflows/factory-run.yml"


class NoRelease(ValueError):
    pass


def find(repo, api, sha: str) -> dict:
    """{"commit", "run", "base"} for the factory run behind a merge commit on main."""
    commits = git(repo, "rev-list", "--parents", "-n1", sha).decode().split()
    if len(commits) != 3:
        raise NoRelease("this is not a merge of one branch into main")
    commit = commits[2]
    mine = [s for s in api.pages(f"commits/{commit}/statuses") if s["context"] == publish.CONTEXT and (s.get("creator") or {}).get("login") == RECORDER]
    if not mine or mine[0]["state"] != "success":
        raise NoRelease(f"no factory run accepted {commit}")
    link = re.fullmatch(r"https://[^/]+/" + re.escape(api.repository) + r"/actions/runs/(\d+)", mine[0]["target_url"] or "")
    if not link:
        raise NoRelease("the acceptance does not name a run of this repository")
    run = api.call("GET", f"actions/runs/{link[1]}")
    if (run["path"].split("@")[0], run["event"], run["head_branch"], run["repository"]["full_name"]) != (RUN_WORKFLOW, "push", "main", api.repository):
        raise NoRelease("the acceptance names a run of another workflow or branch")
    return {"commit": commit, "run": run["id"], "base": run["head_sha"]}


def check(repo, state, sha: str, found: dict) -> dict:
    """The release record, once its files and main have been compared with the accepted commit."""
    record = json.loads(Path(state, "staging/release.json").read_text())
    if publish.verify(repo, state, record["change"], found["base"])["head"] != found["commit"]:
        raise NoRelease("the run's files belong to another commit")
    slug = paths.slug(record["change"])
    # Something else may have been merged since staging. What was accepted together must be released together.
    for folder in (f"pipelines/{slug}", f"evals/{slug}", "contracts", "fixtures", "infra"):
        trees = {git(repo, "rev-parse", f"{rev}:{folder}") for rev in (sha, found["commit"])}
        if len(trees) != 1:
            raise NoRelease(f"{folder} on main is not what staging accepted. Run the factory again")
    return record


def gate(api) -> list[str]:
    """Why the production environment cannot be trusted to wait. Settings that cannot be read count against it."""
    managers, tier = PEOPLE["release_managers"], load_manifest(paths.ROOT / "factory-manifest.yaml")["risk_tier"]
    try:
        settings = api.call("GET", f"environments/{ENVIRONMENT}")
        branches = api.call("GET", f"environments/{ENVIRONMENT}/deployment-branch-policies") if (settings.get("deployment_branch_policy") or {}).get("custom_branch_policies") else {}
    except ApiError as exc:
        return [f"the {ENVIRONMENT} environment cannot be read: {exc}"]
    problems = []
    rules = [rule for rule in settings.get("protection_rules") or [] if rule["type"] == "required_reviewers"]
    reviewers = [r for rule in rules for r in rule["reviewers"]]
    names = [r["reviewer"].get("login") if r["type"] == "User" else f"team {r['reviewer'].get('name')}" for r in reviewers]
    if not names:
        problems.append(f"{ENVIRONMENT} has no required reviewer")
    problems += [f"{n} can approve {ENVIRONMENT}, and is not a release manager" for n in names if n not in managers]
    if tier != "standard" and not (rules and all(rule.get("prevent_self_review") is True for rule in rules)):
        problems.append(f"{ENVIRONMENT} lets people approve their own release, which the {tier} tier forbids")
    if settings.get("can_admins_bypass") is not False:
        problems.append(f"administrators can bypass the approval of {ENVIRONMENT}")
    if [(b["name"], b.get("type", "branch")) for b in branches.get("branch_policies") or []] != [("main", "branch")]:
        problems.append(f"{ENVIRONMENT} can be used from branches other than main")
    return problems


def approved(api, run: int) -> str:
    """The release manager who approved this run. GitHub ignores case in the names of environments."""
    for said in api.call("GET", f"actions/runs/{run}/approvals"):
        who = (said.get("user") or {}).get("login")
        if said["state"] == "approved" and who in PEOPLE["release_managers"] and ENVIRONMENT in [e["name"].lower() for e in said["environments"]]:
            return who
    raise NoRelease("no release manager approved this run")


def report(api, state, url: str) -> int:
    """Tell a person that production was not updated, or was put back."""
    try:
        result = json.loads(Path(state, "production.json").read_text())
        status, change, problems = str(result["status"]), str(result.get("change", "")), [str(p) for p in result["problems"]][:20]
    except (OSError, ValueError, KeyError, TypeError):
        status, change, problems = "ended without a result", "", ["read the run's log"]
    quoted = "\n".join("    " + line for p in problems for line in redact(p)[0][:1500].splitlines())
    body = f"[The run]({url}) of `{change[:100]}` ended: **{status[:40]}**.\n\n{quoted}\n"
    return api.call("POST", "issues", {"title": f"Production release: {status[:40]}", "body": body, "labels": [publish.LABEL]})["number"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["find", "check", "gate", "approved", "report"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--sha")
    ap.add_argument("--state")
    ap.add_argument("--run", type=int)
    ap.add_argument("--url", default="")
    args = ap.parse_args(argv)
    api = Api(os.environ["GH_TOKEN"])
    try:
        if args.action == "gate":
            problems = gate(api)
            print("\n".join(problems) or f"{ENVIRONMENT} waits for {' or '.join(PEOPLE['release_managers'])}")
            return 1 if problems else 0
        if args.action == "approved":
            print(f"approved by {approved(api, args.run)}")
        elif args.action == "report":
            print(f"issue {report(api, args.state, args.url)}")
        else:
            found = find(args.repo, api, args.sha)
            if args.action == "check":
                print(f"{check(args.repo, args.state, args.sha, found)['digest']} is what staging accepted")
            else:
                print("\n".join(f"{k}={v}" for k, v in found.items()))
        return 0
    except (NoRelease, publish.Refused, ApiError, GitError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
