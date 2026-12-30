"""Publish what a factory run produced: a pull request if staging accepted it, an issue for a person if the run halted.

    python -m gates.publish verify  --state DIR --change changes/<id> --base SHA
    python -m gates.publish push    --state DIR ... --as test-author|builder --branch NAME
    python -m gates.publish accept | deploy | open | halt ...

The run's files arrive from a machine on which an agent and its code ran, so nothing in them is taken on trust: every commit
is checked against its author's paths again. Each step uses one identity, whose token is in GH_TOKEN.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from gates import apply_patch, g5, lock, paths
from gates.github import Api, ApiError
from gates.gitio import GitError, commit_sha, git
from gates.redact import redact

CONTEXT = "factory/accepted"
LABEL = "needs-human"
MAX_TRIES = 4  # the first attempt and the three returns a spec can allow at most, for the plan and for the build


class Refused(ValueError):
    pass


def commits(repo, base: str, head: str, change: str) -> list[tuple[str, str]]:
    """[(who, commit)] from base to head: tests, then the plan and its revisions, then the builds, each within its own paths."""
    shas = git(repo, "rev-list", "--reverse", "--topo-order", f"{base}..{head}").decode().split()
    if not 3 <= len(shas) <= 1 + 2 * MAX_TRIES:
        raise Refused(f"{len(shas)} commits, where a run makes one for tests, then one for each plan and each build")
    out, parent, modes = [], base, []
    for sha in shas:
        only_plan = git(repo, "diff", "--name-only", "--no-renames", "-z", parent, sha) == f"{change}/plan.md\0".encode()
        mode = "tests" if not modes else "plan" if len(modes) == 1 or (only_plan and "build" not in modes) else "build"
        modes.append(mode)
        if git(repo, "rev-list", "--parents", "-n1", sha).decode().split() != [sha, parent]:
            raise Refused(f"{sha} does not follow {parent} directly")
        allowed, protected = apply_patch.scope(repo, parent, mode, change)
        problems = apply_patch.check(apply_patch.changed(repo, f"{parent}^{{tree}}", f"{sha}^{{tree}}"), allowed, protected)
        if problems:
            raise Refused(f"{mode} commit {sha}: {'; '.join(problems[:5])}")
        out.append(("test-author" if mode == "tests" else "builder", sha))
        parent = sha
    if not 1 <= modes.count("build") <= MAX_TRIES or modes.count("plan") > MAX_TRIES:
        raise Refused(f"{modes.count('plan')} plans and {modes.count('build')} builds, where a run makes one to {MAX_TRIES} of each")
    return out


def verify(repo, state, change: str, base: str) -> dict:
    """{"head", "tests"}: the commits to push. Raises Refused unless the run ended ready with a matching release record."""
    state, base = Path(state), commit_sha(repo, base)
    read = lambda name: json.loads((state / name).read_text())
    try:
        run, record, locked = read("run.json"), read("staging/release.json"), read("lock.json")
        head = commit_sha(repo, record["commit"])
        if (run["base"], run["head"], run["change"], run["steps"][-1]["step"]) != (base, head, change, "ready"):
            raise Refused("the run did not end ready at the released commit")
        if record["change"] != change or record["lock_sha256"] != g5.lock_digest(locked):
            raise Refused("the release record belongs to another change or lock")
        listed = commits(repo, base, head, change)
        problems = lock.verify(repo, head, locked)
        if locked["commit"] != listed[0][1] or problems:
            raise Refused("the locked folders are not the ones the Test Author wrote")
    except (OSError, ValueError, KeyError, IndexError, TypeError, GitError) as exc:
        raise exc if isinstance(exc, Refused) else Refused(f"the run's files are incomplete: {exc!r}") from None
    return {"head": head, "tests": listed[0][1]}


def accept(api, head: str, url: str):
    api.call("POST", f"statuses/{head}", {"state": "success", "context": CONTEXT, "target_url": url, "description": "Passed G0 to G5 in this run"})


def deploy(api, head: str, url: str):
    """Record the staging deployment."""
    made = api.call("POST", "deployments", {"ref": head, "environment": "staging", "auto_merge": False, "required_contexts": [], "transient_environment": True,
                                            "description": "Throwaway cluster, accepted by G5"})
    # The cluster was deleted at the end of the run.
    for state in ("success", "inactive"):
        api.call("POST", f"deployments/{made['id']}/statuses", {"state": state, "log_url": url, "auto_inactive": False})


def open_pull(api, state, change: str, branch: str, url: str) -> int:
    record = json.loads(Path(state, "staging/release.json").read_text())
    numbers = "\n".join(f"| {k} | {v} |" for k, v in {**record["metrics"], **record["slos"]}.items())
    body = f"""Built by the factory from the approved spec in `{change}`. Staging accepted commit `{record['commit']}`.

| Measured in staging | Value |
| --- | --- |
{numbers}

Image `{record['digest']}`. [The run]({url}) has the gate results and the release record.

Merging needs a code owner's approval. Merging starts the production workflow, which then waits for the release manager.
"""
    return api.call("POST", "pulls", {"title": f"Build {record['spec_id']}", "head": branch, "base": "main", "body": body})["number"]


def halt(api, state, change: str, url: str) -> int:
    """Tell a person why the run stopped."""
    try:
        note = json.loads(Path(state, "halt.json").read_text())
        problems, step, needs = [str(p) for p in note["problems"]][:20], str(note["at"]), str(note["needs"])
    except (OSError, ValueError, KeyError, TypeError):
        problems, step, needs = ["the run ended without a result"], "unknown", "a person to read the run's log"
    # In code blocks, because a problem can quote what an agent wrote.
    quoted = "\n".join("    " + line for p in problems for line in redact(p)[0][:1500].splitlines())
    body = f"[The run]({url}) for `{change}` stopped at **{step[:60]}**.\n\nIt needs: {redact(needs)[0][:300]}\n\n{quoted}\n"
    return api.call("POST", "issues", {"title": f"Factory run halted: {change.removeprefix('changes/')}", "body": body, "labels": [LABEL]})["number"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["verify", "push", "accept", "deploy", "open", "halt"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--state", required=True)
    ap.add_argument("--change", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--branch")
    ap.add_argument("--as", dest="who", choices=["test-author", "builder"])
    ap.add_argument("--url", default="")
    args = ap.parse_args(argv)
    try:
        paths.slug(args.change)
        if args.action == "halt":
            print(f"issue {halt(Api(os.environ['GH_TOKEN']), args.state, args.change, args.url)}")
            return 0
        found = verify(args.repo, args.state, args.change, args.base)
        if args.action == "verify":
            print(json.dumps(found))
            return 0
        api = Api(os.environ["GH_TOKEN"])
        if args.action == "push":
            api.push(args.repo, found["tests"] if args.who == "test-author" else found["head"], args.branch)
        elif args.action == "accept":
            accept(api, found["head"], args.url)
        elif args.action == "deploy":
            deploy(api, found["head"], args.url)
        else:
            print(f"pull request {open_pull(api, args.state, args.change, args.branch, args.url)}")
        return 0
    except (Refused, ApiError, GitError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
