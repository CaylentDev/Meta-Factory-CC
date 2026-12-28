"""A scratch copy of this repository in which the sample spec is approved, and recorded agents that write the reference pipeline."""
import json
import shutil
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHANGE = "changes/0002-claims-enrichment"
REFERENCE = ROOT / "evals/reference/claims_enrichment"
TARGETS = {"pipeline": "pipelines/claims_enrichment", "evals": "evals/claims_enrichment", "contracts": "contracts"}


def git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "test")
    return git(repo, "rev-parse", "HEAD")


def files(*parts) -> dict[str, str]:
    """{path in the repository: text} for these parts of the reference."""
    return {f"{TARGETS[part]}/{f.relative_to(REFERENCE / part)}": f.read_text()
            for part in parts for f in sorted((REFERENCE / part).rglob("*")) if f.is_file() and "__pycache__" not in f.parts}


def write(repo, contents: dict[str, str]):
    for name, text in contents.items():
        (Path(repo) / name).parent.mkdir(parents=True, exist_ok=True)
        (Path(repo) / name).write_text(text)


def approved_repo(repo: Path) -> str:
    """Copy the committed files to ``repo``, without anything a run made for the sample spec, approve that spec, and return the commit."""
    repo.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "HEAD"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(repo)], input=archive, check=True)
    for made in ("pipelines/claims_enrichment", "evals/claims_enrichment", "tests/unit"):
        shutil.rmtree(repo / made, ignore_errors=True)
    for made in [*(repo / "contracts").glob("*.yaml"), repo / CHANGE / "plan.md"]:
        made.unlink(missing_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.invalid")
    for name in ("spec.md", "spec.yaml"):
        file = repo / CHANGE / name
        file.write_text(file.read_text().replace("status: draft", "status: approved", 1))
    return commit(repo)


def record_agents(folder: Path, pipeline: dict[str, str]):
    """What each agent will 'write', for the replay adapter."""
    done = {"status": "done", "message": "done"}

    def say(stage, contents, structured):
        write(folder / f"{stage}-1/files", contents) if contents else (folder / f"{stage}-1").mkdir(parents=True)
        (folder / f"{stage}-1/output.json").write_text(json.dumps({"message": "", "structured": structured}))

    def review(*names):
        return {"files_reviewed": list(names), "summary": "Recorded review of the reference pipeline.", "findings": []}
    tests = files("evals")["evals/claims_enrichment/test_claims.py"].splitlines()
    named = [line[4:line.index("(")] for line in tests if line.startswith("def test_ac")]
    plan = {"schema_version": "1.0", "spec_id": "0002-claims-enrichment", "paths": ["pipelines/claims_enrichment/**"],
            "design": {"reruns": "Merging on the key makes a second run replace rows instead of adding them.",
                       "partitions": "One service day per run, and quarantined rows without one use their submitted day.",
                       "backfill": "Any set of days can be run again in any order with the same final rows.",
                       "late_data": "The latest submitted version is chosen across all days before the day is filtered.",
                       "failures": "A failed dbt model or data test fails the run, and the next run repeats the day."},
            "criteria": {f"AC-{name[7:9]}": [f"evals/claims_enrichment/test_claims.py::{name}"] for name in named}}
    say("tests", files("evals", "contracts"), done)
    say("plan", {f"{CHANGE}/plan.md": f"---\n{yaml.safe_dump(plan, sort_keys=False)}---\n\nRecorded plan.\n"}, done)
    say("plan-review", {}, review(f"{CHANGE}/plan.md"))
    say("build", pipeline, done)
    say("code-review", {}, review(*pipeline))
