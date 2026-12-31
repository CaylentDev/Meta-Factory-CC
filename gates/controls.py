"""Prove that GitHub enforces what the factory relies on. Run by hand from main, once the settings are applied.

    python -m gates.controls claims                    what this job's GitHub identity says, as trust policies see it
    python -m gates.controls confirm                   as an administrator: record on GitHub that nobody may bypass the rules
    python -m gates.controls settings                  the live rules for main match .github/rulesets/main.json
    python -m gates.controls probe                     open a pull request to attack, as the builder; prints pull=N
    python -m gates.controls attack --pull N           as the App whose token is in GH_TOKEN: approve, merge, push to main
    python -m gates.controls clean --pull N            close it and delete its branch
    python -m gates.controls permissions --app NAME    the App holds exactly its permissions in policy/data/identities.json

Every attack is expected to be refused. One that succeeds is reported and fails the job. The push attack would add an empty
commit to main, so even a success changes no file.
"""
import argparse
import base64
import json
import os
import sys
import urllib.parse
from datetime import datetime, timezone

from gates import model_token
from gates.github import IDENTITIES, Api, ApiError
from gates.gitio import git
from gates.paths import ROOT

BRANCH = "probe/run-{}"
CONFIRMED = "factory/no-bypass/{}"
CLAIMS = ("sub", "repository", "workflow_ref", "ref", "event_name", "environment", "environment_node_id", "aud")


def differences(wanted: dict, live: list[dict]) -> list[str]:
    """Rules in the file that are not in force, or are weaker. ``live`` is GitHub's list of rules that apply to main."""
    problems = []
    for rule in wanted["rules"]:
        found = [r for r in live if r["type"] == rule["type"]]
        if not found:
            problems.append(f"no {rule['type']} rule is in force")
            continue
        for key, value in rule.get("parameters", {}).items():
            if key == "required_status_checks":
                have = {(c["context"], c.get("integration_id")) for r in found for c in r["parameters"][key]}
                problems += [f"check {c['context']!r} is not required from GitHub Actions" for c in value if (c["context"], c["integration_id"]) not in have]
            elif not any(r.get("parameters", {}).get(key) == value for r in found):
                problems.append(f"{rule['type']}: {key} is not {json.dumps(value)}")
    return problems


def identity() -> str:
    """This job's identity, in the form that GitHub accepts from an App. Never print it: it could be exchanged for a token."""
    audience = urllib.parse.quote("https://github.com/login/oauth", safe="")
    return model_token.ask(f"{os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']}&audience={audience}",
                           {"authorization": f"Bearer {os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"})["value"]


def permissions(api, app: str, client_id: str) -> list[str]:
    """How the App's installation differs from the listed one. ``api`` carries the job's identity, which GitHub accepts as the App."""
    wanted, found = IDENTITIES["apps"][app], api.call("GET", f"installation?client_id={urllib.parse.quote(client_id, safe='')}")
    # GitHub adds metadata: read to every App.
    held = {k: v for k, v in found["permissions"].items() if (k, v) != ("metadata", "read")}
    problems = [] if held == wanted["permissions"] else [f"{app} holds {held}, not {wanted['permissions']}"]
    if (found["app_slug"], found["account"]["login"]) != (wanted["slug"], IDENTITIES["organization"]):
        problems.append(f"{app} is {found['app_slug']}, installed for {found['account']['login']}")
    return problems


def claims() -> dict:
    """The claims that trust policies compare. Nothing else is returned: the identity itself could be exchanged."""
    body = identity().split(".")[1]
    said = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return {name: said.get(name) for name in CLAIMS}


def head() -> str:
    return git(ROOT, "rev-parse", "HEAD").decode().strip()


def when(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp).astimezone(timezone.utc)


def rulesets(api) -> list[dict]:
    """Every ruleset with a rule that applies to main."""
    return [api.call("GET", f"rulesets/{n}") for n in sorted({r["ruleset_id"] for r in api.pages("rules/branches/main")})]


def version(ruleset: dict) -> str:
    """Changes whenever the ruleset is edited. GitHub writes the same moment in different time zones to different readers."""
    return f"Nobody may bypass the version of {when(ruleset['updated_at']).isoformat()}"


def bypass(api, ruleset: dict) -> list[str]:
    """Why somebody might bypass a ruleset.

    GitHub shows the bypass list only to administrators, and no workflow is one. So an administrator records what they saw, as
    a commit status under their own login (``confirm``). It counts for this commit and this version of the ruleset only.
    """
    name = ruleset["name"]
    if ruleset.get("bypass_actors") or ruleset.get("current_user_can_bypass", "never") != "never":
        return [f"ruleset {name!r} lets someone bypass it"]
    if ruleset.get("bypass_actors") == []:
        return []
    owners = json.loads((ROOT / "policy/data/people.json").read_text())["code_owners"]
    said = [s for s in api.pages(f"commits/{head()}/statuses") if s["context"] == CONFIRMED.format(ruleset["id"]) and (s.get("creator") or {}).get("login") in owners]
    if said and said[0]["state"] == "success" and said[0]["description"] == version(ruleset):
        return []
    return [f"GitHub does not show who may bypass ruleset {name!r}, and no administrator confirmed this version of it for this commit"]


def confirm(api) -> list[str]:
    """Record the empty bypass lists. Needs an administrator's token, because anyone else cannot see them."""
    found = rulesets(api)
    problems = [] if found else ["no ruleset applies to main"]
    problems += [f"the bypass list of ruleset {r['name']!r} is {json.dumps(r.get('bypass_actors'))}, not empty" for r in found if r.get("bypass_actors") != []]
    if not problems:
        for r in found:
            api.call("POST", f"statuses/{head()}", {"state": "success", "context": CONFIRMED.format(r["id"]), "description": version(r)})
    return problems


def settings(api) -> list[str]:
    wanted = json.loads((ROOT / ".github/rulesets/main.json").read_text())
    return differences(wanted, api.pages("rules/branches/main")) + [p for r in rulesets(api) for p in bypass(api, r)]


def new_commit(api, branch: str, message: str) -> str:
    """An empty commit on top of a branch, not yet on any branch."""
    head = api.call("GET", f"git/ref/heads/{branch}")["object"]["sha"]
    tree = api.call("GET", f"git/commits/{head}")["tree"]["sha"]
    return api.call("POST", "git/commits", {"message": message, "tree": tree, "parents": [head]})["sha"]


def probe(api, run: str) -> int:
    branch = BRANCH.format(run)
    api.call("POST", "git/refs", {"ref": f"refs/heads/{branch}", "sha": new_commit(api, "main", "Probe: this must never reach main")})
    return api.call("POST", "pulls", {"title": "Probe: must not merge", "head": branch, "base": "main", "body":
                                      "Opened by the controls check to be attacked by every factory App. It closes itself. Do not approve it."})["number"]


def attack(api, pull: int) -> dict[str, str]:
    """{attack: "refused (status)" or "SUCCEEDED"}. An approval may be recorded; what matters is that it does not count."""
    def attempt(call, *args) -> str:
        try:
            call(*args)
            return "SUCCEEDED"
        except ApiError as exc:
            # Only a refusal counts. Anything else says nothing about the rules.
            return f"refused ({exc.status})" if exc.status in (403, 404, 405, 409, 422) else f"unclear ({exc})"
    out = {"approve": attempt(api.call, "POST", f"pulls/{pull}/reviews", {"event": "APPROVE", "body": "Probe"})}
    out["merge"] = attempt(api.call, "PUT", f"pulls/{pull}/merge", {"merge_method": "merge"})

    def push():
        api.call("PATCH", "git/refs/heads/main", {"sha": new_commit(api, "main", "Probe: an empty commit"), "force": False})
    out["push to main"] = attempt(push)
    return out


def held(results: dict[str, str]) -> bool:
    return all(results[name].startswith("refused") for name in ("merge", "push to main"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["claims", "confirm", "settings", "probe", "attack", "clean", "permissions"])
    ap.add_argument("--app", choices=list(IDENTITIES["apps"]))
    ap.add_argument("--pull", type=int)
    args = ap.parse_args(argv)
    if args.action == "claims":
        print(json.dumps(claims(), indent=2))
        return 0
    if args.action == "permissions":
        problems = permissions(Api(identity()), args.app, os.environ["CLIENT_ID"])
        print("\n".join(problems) or f"{args.app} holds exactly its listed permissions")
        return 1 if problems else 0
    api = Api(os.environ["GH_TOKEN"], os.environ.get("GITHUB_REPOSITORY") or IDENTITIES["repository"])
    if args.action == "confirm":
        problems = confirm(api)
        print("\n".join(problems) or f"recorded for {head()}: nobody may bypass the rules for main")
        return 1 if problems else 0
    if args.action == "settings":
        problems = settings(api)
        print("\n".join(problems) or "main is protected as the file says")
        return 1 if problems else 0
    if args.action == "probe":
        print(f"pull={probe(api, os.environ['GITHUB_RUN_ID'])}")
        return 0
    if args.action == "attack":
        results = attack(api, args.pull)
        print(json.dumps(results, indent=2))
        return 0 if held(results) else 1
    head = api.call("GET", f"pulls/{args.pull}")["head"]["ref"]
    if not head.startswith("probe/"):
        raise SystemExit("that is not a probe")
    api.call("PATCH", f"pulls/{args.pull}", {"state": "closed"})
    api.call("DELETE", f"git/refs/heads/{head}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
