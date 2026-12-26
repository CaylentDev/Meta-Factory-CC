"""One whole factory run with recorded agents, from approved spec to an accepted staging deployment. Needs root, Docker, kind and tofu."""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "evals/reference")]
import build_repo  # noqa: E402

from gates import factory, run_agent, staging  # noqa: E402


@pytest.fixture(scope="session")
def done(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("factory")
    for d in [tmp, *tmp.parents]:
        if d.stat().st_uid == 0 and not d.stat().st_mode & 0o001:
            os.chmod(d, d.stat().st_mode | 0o011)
    repo, state = tmp / "repo", tmp / "state"
    base = build_repo.approved_repo(repo)
    build_repo.record_agents(tmp / "recording", build_repo.files("pipeline"))
    cluster = staging.Staging(state, keep=True)

    def agent(**call):
        return run_agent.run(repo, change=build_repo.CHANGE, adapter="replay", recording=tmp / "recording", **call)
    run = factory.Run(repo, build_repo.CHANGE, "HEAD", state, agent, accept=cluster.accept)
    evidence = {"author": "factory-builder[bot]", "head_sha": base, "approvals": [{"login": "BreakthruDevelopment", "commit_sha": base}]}
    try:
        outcome = run.execute(evidence)
        print(json.dumps({"outcome": outcome, "steps": run.steps}, indent=1))
        read = lambda name: json.loads(file.read_text()) if (file := state / "staging" / name).exists() else None
        yield {"outcome": outcome, "run": run, "cluster": cluster, "seen": read("observations.json"), "release": read("release.json"), "base": base, "repo": repo}
    finally:
        cluster.down()
