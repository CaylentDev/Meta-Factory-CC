"""G0: a person approved this spec, and policy allows it.

The approval evidence is collected from GitHub by the workflow. This program only judges it, so it can be tested without
GitHub:

    {"author": login, "head_sha": sha, "approvals": [{"login": login, "commit_sha": sha}]}
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from gates import paths
from gates.gitio import GitError, git
from gates.specdoc import SpecError, load_manifest, load_spec
from gates.verdict import Verdict

PEOPLE = json.loads((paths.ROOT / "policy/data/people.json").read_text())


def policy(manifest: dict, spec: dict) -> list[str]:
    """OPA's refusals. No answer from OPA is a refusal too."""
    opa = shutil.which("opa")
    if not opa:
        return ["policy could not be checked: opa is not installed"]
    run = subprocess.run([opa, "eval", "--format=json", "--data", str(paths.ROOT / "policy"), "--stdin-input", "data.factory.classification"],
                         input=json.dumps({"manifest": manifest, "spec": spec}), capture_output=True, text=True)
    try:
        value = json.loads(run.stdout)["result"][0]["expressions"][0]["value"]
        denied, allowed = sorted(value["deny"]), value["allow"] is True
    except (ValueError, KeyError, IndexError, TypeError):
        return [f"policy could not be checked: {run.stderr.strip()[:200]}"]
    return denied or ([] if allowed else ["policy did not allow this spec"])


def same(login) -> str:
    """GitHub ignores case in logins."""
    return str(login or "").casefold()


def owners(spec: dict) -> list[str]:
    """Owners that the spec names but policy does not. A spec cannot appoint its own."""
    named = spec["owners"]
    problems = [f"{named['product_owner']} is not a product owner"] if named["product_owner"] not in PEOPLE["product_owners"] else []
    if PEOPLE["people"].get(named["release_manager"]) not in PEOPLE["release_managers"]:
        problems.append(f"{named['release_manager']} is not a release manager")
    return problems + [f"{who} does not own {area} policy" for area, who in named["policy_owners"].items() if who not in PEOPLE["policy_owners"].get(area, [])]


def approvals(spec: dict, evidence: dict, manifest: dict) -> list[str]:
    """Problems with who approved. An approval counts only for the exact commit that was proposed."""
    head, author = evidence.get("head_sha"), evidence.get("author")
    people = {same(a["login"]) for a in evidence.get("approvals", []) if head and a["commit_sha"] == head and same(a["login"]) != same(author) and not a["login"].endswith("[bot]")}
    problems = []
    if not people & {same(o) for o in PEOPLE["code_owners"]}:
        problems.append("no code owner approved the final version of the spec")

    def need(what: str, who: str):
        if same(PEOPLE["people"].get(who)) not in people:
            problems.append(f"{what} needs approval from {who}")
    need("the spec", spec["owners"]["product_owner"])
    for concern in spec.get("concerns", []):
        need(f"{concern['id']}, on {concern['policy_area']} policy,", spec["owners"]["policy_owners"][concern["policy_area"]])
    # The Rego rules check that this is the owner of data policy. That the owner agreed is on GitHub, so it is checked here.
    for lowered in spec.get("declassifications", []):
        need(f"declassifying {lowered['output']}", lowered["approved_by"])
    exception = (manifest.get("exceptions") or {}).get("masked_staging")
    if exception and "masked" in (manifest["staging_data"], spec["staging_data"]):
        need("the exception for masked staging data", exception["approved_by"])
    return problems


def check(repo, base: str, change: str, evidence: dict) -> tuple[Verdict, dict | None]:
    """The verdict, and the spec if it could be read."""
    verdict, spec = Verdict("G0"), None
    try:
        with tempfile.TemporaryDirectory() as scratch:
            Path(scratch, "manifest.yaml").write_bytes(git(repo, "show", f"{base}:factory-manifest.yaml"))
            manifest = load_manifest(Path(scratch, "manifest.yaml"))
            folder = Path(scratch, change.rsplit("/", 1)[-1])
            folder.mkdir()
            for name in ("spec.md", "spec.yaml"):
                (folder / name).write_bytes(git(repo, "show", f"{base}:{change}/{name}"))
            spec = load_spec(folder)
        if spec["status"] != "approved":
            verdict.problems.append(f"the spec's status is {spec['status']}, not approved")
        verdict.problems += policy(manifest, spec)
        verdict.problems += owners(spec) + approvals(spec, evidence, manifest)
        head = evidence.get("head_sha")
        if head and git(repo, "rev-parse", f"{head}:{change}/spec.md") != git(repo, "rev-parse", f"{base}:{change}/spec.md"):
            verdict.problems.append("the spec on main is not the one that was approved")
    except SpecError as exc:
        verdict.problems += exc.problems
    except (GitError, OSError, KeyError, TypeError) as exc:
        verdict.problems.append(f"G0 could not be checked: {exc!r}")
    return verdict, spec
