"""One whole factory run with recorded agents, ending in a real throwaway cluster. For the tests that need root, Docker, kind and tofu."""
import json
import os
from pathlib import Path

import build_repo

from gates import factory, run_agent


def run(tmp: Path, cluster) -> dict:
    """``cluster`` is a gates.staging.Staging whose state is ``tmp/state``."""
    for d in [tmp, *tmp.parents]:
        if d.stat().st_uid == 0 and not d.stat().st_mode & 0o001:
            os.chmod(d, d.stat().st_mode | 0o011)
    repo, state = tmp / "repo", tmp / "state"
    base = build_repo.approved_repo(repo)
    build_repo.record_agents(tmp / "recording", build_repo.files("pipeline"))

    def agent(**call):
        return run_agent.run(repo, change=build_repo.CHANGE, adapter="replay", recording=tmp / "recording", **call)
    made = factory.Run(repo, build_repo.CHANGE, "HEAD", state, agent, accept=cluster.accept)
    outcome = made.execute({"author": "factory-builder[bot]", "head_sha": base, "approvals": [{"login": "BreakthruDevelopment", "commit_sha": base}]})
    print(json.dumps({"outcome": outcome, "steps": made.steps}, indent=1))

    def read(name):
        file = state / "staging" / name
        return json.loads(file.read_text()) if file.exists() else None
    return {"outcome": outcome, "run": made, "cluster": cluster, "seen": read("observations.json"), "release": read("release.json"), "base": base, "repo": repo, "state": state}
