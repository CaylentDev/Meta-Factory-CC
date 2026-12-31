"""Level G of ./verify.sh: read from GitHub whether the settings are in force and what the last runs did. Changes nothing.

Needs a token in GH_TOKEN that can read the repository and its Actions. The attacks themselves are made by
.github/workflows/prove-controls.yml, with the Apps' own tokens. This reads their result.
"""
import os
from datetime import datetime, timedelta, timezone

from gates import controls, paths, publish, release
from gates.github import IDENTITIES, Api, ApiError, bot
from gates.merge_check import RECORDER

SAMPLE = "changes/0002-claims-enrichment"  # what AC-19 and EX1 are about
MODEL_STEP = "Start the model gateway"  # signs in to the real model
MAX_AGE = timedelta(days=7)  # an App's permissions can change on GitHub without a commit
PERMISSIONS_STEP = "The App holds exactly its listed permissions"


class NotShown(Exception):
    """GitHub does not show what the check needs to see."""


def require(ok, message: str):
    if not ok:
        raise NotShown(message)


def latest(api, workflow: str, commit: str = "") -> dict:
    """The newest finished run of a workflow on main, or of one commit of main."""
    only = f"&head_sha={commit}" if commit else ""
    runs = api.call("GET", f"actions/workflows/{workflow}/runs?branch=main&status=completed&per_page=1{only}")["workflow_runs"]
    require(runs, f"{workflow} has never finished on main" + (f" at commit {commit}" if commit else ""))
    require(runs[0]["conclusion"] == "success", f"the latest run of {workflow} ended as {runs[0]['conclusion']}: {runs[0]['html_url']}")
    return runs[0]


def ruleset(api):
    problems = controls.settings(api)
    require(not problems, "; ".join(problems))
    return "every rule in the file is in force, with no bypass", []


def proven(api) -> tuple[dict, dict]:
    """The run of prove-controls.yml, and each App's job in it. It must be about this commit, the rules as they are now, and recent."""
    run = latest(api, "prove-controls.yml", controls.head())
    require(run["head_sha"] == controls.head(), "prove-controls.yml ran at another commit")
    jobs = {j["name"]: j for j in api.call("GET", f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]}
    mine = {app: jobs.get(f"Attack as {app}") for app in IDENTITIES["apps"]}
    changed = max((controls.when(r["updated_at"]) for r in controls.rulesets(api)), default=None)
    require(changed, "no ruleset applies to main")
    for app, job in mine.items():
        require(job and job["conclusion"] == "success", f"no successful attack test as {app}")
        started = controls.when(job["started_at"])
        require(started > changed, f"the rules for main were edited after the attack as {app}. Run prove-controls.yml again")
        require(datetime.now(timezone.utc) - started < MAX_AGE, f"the attack as {app} is more than {MAX_AGE.days} days old. Run prove-controls.yml again")
    return run, mine


def attacks(api):
    run, _ = proven(api)
    return f"refused for all {len(IDENTITIES['apps'])} Apps, at commit {run['head_sha']}", [run["html_url"]]


def production_gate(api):
    problems = release.gate(api)
    require(not problems, "; ".join(problems))
    return "the release manager must approve, administrators cannot bypass, and only main can use it", []


def release_history(api):
    run = latest(api, "production.yml")
    who = release.approved(api, run["id"])
    return f"approved by {who}, then released", [run["html_url"]]


def live_run(api):
    """AC-19. Between the merged spec and the accepted commit, no person did anything.

    Nothing here rests on the names in commits, which anyone can write. GitHub itself says who pushed and who set a status.
    """
    run = latest(api, "factory-run.yml")
    require(run["event"] == "push" and run["path"].split("@")[0] == release.RUN_WORKFLOW, "the run was not started by a merge")
    require(run["run_attempt"] == 1, f"a person started the run again: attempt {run['run_attempt']}")
    require(not api.call("GET", f"actions/runs/{run['id']}/approvals"), "a person approved a step of the run")
    steps = {(j["name"], s["name"]): s["conclusion"] for j in api.call("GET", f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"] for s in j.get("steps") or []}
    require(steps.get(("Build and staging", MODEL_STEP)) == "success", "the run did not sign in to a real model")
    branch = f"factory/run-{run['id']}-1"
    pulls = api.call("GET", f"pulls?state=all&head={api.repository.split('/')[0]}:{branch}")
    require(len(pulls) == 1 and pulls[0]["user"]["login"] == bot("builder"), "the builder App opened no pull request for the run")
    head = pulls[0]["head"]["sha"]
    accepted = [s for s in api.pages(f"commits/{head}/statuses") if s["context"] == publish.CONTEXT and (s.get("creator") or {}).get("login") == RECORDER]
    require(accepted and accepted[0]["state"] == "success" and accepted[0]["target_url"] == run["html_url"], "the pull request's commit is not the one that staging accepted")
    # Not api.pages, because GitHub ignores page numbers here.
    pushes = [a for a in api.call("GET", f"activity?ref=refs/heads/{branch}&per_page=100") if a["activity_type"] != "branch_deletion"]
    others = sorted({(a.get("actor") or {}).get("login") or "someone unknown" for a in pushes} - {bot("test-author"), bot("builder")})
    require(not others, f"pushed to by {', '.join(others)}")
    require(pushes and pushes[0]["after"] == head and pushes[-1]["activity_type"] == "branch_creation", "GitHub does not show every push to the run's branch")
    folder = f"pipelines/{paths.slug(SAMPLE)}/"
    require(any(f["filename"].startswith(folder) for f in api.pages(f"pulls/{pulls[0]['number']}/files")), f"the run did not build {folder}")
    return f"commit {head} of {folder} was built and accepted by one run, untouched", [run["html_url"], pulls[0]["html_url"]]


def app_permissions(api):
    """GitHub shows an App's permissions only to the App itself, so each App compared its own in this run."""
    run, jobs = proven(api)
    for app, job in jobs.items():
        done = [s["conclusion"] for s in job.get("steps") or [] if s["name"] == PERMISSIONS_STEP]
        require(done == ["success"], f"{app} was not shown to hold exactly its listed permissions")
    return f"each App holds exactly its listed permissions, at commit {run['head_sha']}", [run["html_url"]]


PROBES = {f.__name__: f for f in (ruleset, attacks, production_gate, release_history, live_run, app_permissions)}


def probe(name: str, api=None) -> tuple[str, str, list[str]]:
    """(status, observed, evidence)"""
    if api is None:
        if not os.environ.get("GH_TOKEN"):
            return "skipped", "GH_TOKEN is not set", []
        api = Api(os.environ["GH_TOKEN"], os.environ.get("GITHUB_REPOSITORY") or IDENTITIES["repository"])
    try:
        observed, evidence = PROBES[name](api)
        return "pass", observed, evidence
    except (NotShown, release.NoRelease) as exc:
        return "fail", str(exc), []
    except (ApiError, OSError, KeyError, TypeError, ValueError, IndexError) as exc:
        return "error", f"GitHub could not be read: {type(exc).__name__}: {exc}", []
