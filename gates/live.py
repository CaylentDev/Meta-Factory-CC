"""Level G of ./verify.sh: read from GitHub whether the settings are in force and what the last runs did. Changes nothing.

Needs a token in GH_TOKEN that can read the repository and its Actions. The attacks themselves are made by
.github/workflows/prove-controls.yml, with the Apps' own tokens. This reads their result.
"""
import os

from gates import controls, publish, release
from gates.github import IDENTITIES, Api, ApiError, bot
from gates.merge_check import RECORDER

PERMISSIONS_STEP = "The App holds exactly its listed permissions"


class NotShown(Exception):
    """GitHub does not show what the check needs to see."""


def require(ok, message: str):
    if not ok:
        raise NotShown(message)


def latest(api, workflow: str) -> dict:
    """The newest finished run of a workflow on main."""
    runs = api.call("GET", f"actions/workflows/{workflow}/runs?branch=main&status=completed&per_page=1")["workflow_runs"]
    require(runs, f"{workflow} has never finished on main")
    require(runs[0]["conclusion"] == "success", f"the latest run of {workflow} ended as {runs[0]['conclusion']}: {runs[0]['html_url']}")
    return runs[0]


def ruleset(api):
    problems = controls.settings(api)
    require(not problems, "; ".join(problems))
    return "every rule in the file is in force, with no bypass", []


def attacks(api):
    run = latest(api, "prove-controls.yml")
    jobs = {j["name"]: j["conclusion"] for j in api.call("GET", f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]}
    for app in IDENTITIES["apps"]:
        require(jobs.get(f"Attack as {app}") == "success", f"no successful attack test as {app}")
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
    """AC-19. Between the merged spec and the accepted commit, no person did anything."""
    run = latest(api, "factory-run.yml")
    require(run["event"] == "push", "the run was not started by a merge")
    require(run["run_attempt"] == 1, f"a person started the run again: attempt {run['run_attempt']}")
    require(not api.call("GET", f"actions/runs/{run['id']}/approvals"), "a person approved a step of the run")
    branch = f"factory/run-{run['id']}-1"
    pulls = api.call("GET", f"pulls?state=all&head={api.repository.split('/')[0]}:{branch}")
    require(len(pulls) == 1 and pulls[0]["user"]["login"] == bot("builder"), "the builder App opened no pull request for the run")
    head = pulls[0]["head"]["sha"]
    accepted = [s for s in api.pages(f"commits/{head}/statuses") if s["context"] == publish.CONTEXT and (s.get("creator") or {}).get("login") == RECORDER]
    require(accepted and accepted[0]["state"] == "success" and str(accepted[0]["target_url"]).endswith(f"/runs/{run['id']}"), "the pull request's commit is not the one that staging accepted")
    commits = api.pages(f"pulls/{pulls[0]['number']}/commits")
    people = sorted({c["commit"]["author"]["name"] for c in commits} - {"factory-test-author[bot]", "factory-builder[bot]"})
    require(commits and not people, f"commits by {', '.join(people)}")
    return f"commit {head} was built and accepted by one run, untouched", [run["html_url"], pulls[0]["html_url"]]


def app_permissions(api):
    """GitHub shows an App's permissions only to the App itself, so each App compared its own in this run."""
    run = latest(api, "prove-controls.yml")
    jobs = {j["name"]: j.get("steps") or [] for j in api.call("GET", f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]}
    for app in IDENTITIES["apps"]:
        done = [s["conclusion"] for s in jobs.get(f"Attack as {app}", []) if s["name"] == PERMISSIONS_STEP]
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
    except (ApiError, OSError, KeyError, TypeError, IndexError) as exc:
        return "error", f"GitHub could not be read: {type(exc).__name__}: {exc}", []
