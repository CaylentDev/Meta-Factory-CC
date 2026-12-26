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


def approvals(spec: dict, evidence: dict) -> list[str]:
    """Problems with who approved. An approval counts only for the exact commit that was proposed."""
    head, author = evidence.get("head_sha"), evidence.get("author")
    people = {a["login"] for a in evidence.get("approvals", []) if head and a["commit_sha"] == head and a["login"] != author and not a["login"].endswith("[bot]")}
    problems = []
    if not people & set(PEOPLE["code_owners"]):
        problems.append("no code owner approved the final version of the spec")
    for concern in spec.get("concerns", []):
        owner = spec["owners"]["policy_owners"][concern["policy_area"]]
        if PEOPLE["people"].get(owner) not in people:
            problems.append(f"{concern['id']} needs approval from {owner}, who owns {concern['policy_area']} policy")
    return problems


def check(repo, base: str, change: str, evidence: dict, manifest=None) -> tuple[Verdict, dict | None]:
    """The verdict, and the spec if it could be read."""
    verdict, spec = Verdict("G0"), None
    try:
        manifest = manifest or load_manifest(paths.ROOT / "factory-manifest.yaml")
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch, change.rsplit("/", 1)[-1])
            folder.mkdir()
            for name in ("spec.md", "spec.yaml"):
                (folder / name).write_bytes(git(repo, "show", f"{base}:{change}/{name}"))
            spec = load_spec(folder)
        if spec["status"] != "approved":
            verdict.problems.append(f"the spec's status is {spec['status']}, not approved")
        verdict.problems += policy(manifest, spec)
        verdict.problems += approvals(spec, evidence)
        head = evidence.get("head_sha")
        if head and git(repo, "rev-parse", f"{head}:{change}/spec.md") != git(repo, "rev-parse", f"{base}:{change}/spec.md"):
            verdict.problems.append("the spec on main is not the one that was approved")
    except SpecError as exc:
        verdict.problems += exc.problems
    except (GitError, OSError, KeyError, TypeError) as exc:
        verdict.problems.append(f"G0 could not be checked: {exc!r}")
    return verdict, spec
