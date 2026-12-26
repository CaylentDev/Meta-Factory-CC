"""AC-15, the cluster half: what staging accepted is promoted, and bad releases are stopped or undone. Needs root, Docker, kind and tofu."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "evals/reference")]
import build_repo  # noqa: E402
import recorded  # noqa: E402

from gates import production, staging, workspace  # noqa: E402

MART = "pipelines/claims_enrichment/dbt/models/claims_enriched.sql"
WHERE = "where reason is null\n"
# Ignores the large claims everywhere, or only in production, where no earlier test could have seen it.
BAD = {"everywhere": "where reason is null and billed_amount < 500\n",
       "only in production": "where reason is null and ('{{ env_var('LAKE_WAREHOUSE') }}' <> 'production' or billed_amount < 500)\n"}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """A run accepted by staging, whose cluster is gone, and a production made from the files it left."""
    tmp = tmp_path_factory.mktemp("factory")
    before = staging.Staging(tmp / "state", save=True)
    live = production.Production(tmp / "state")
    try:
        done = recorded.run(tmp, before)
        assert done["outcome"]["result"] == "ready", done["outcome"]
        spec = workspace.read_spec(done["repo"], done["release"]["commit"], build_repo.CHANGE)
        live.start(done["repo"], done["release"], done["state"] / "staging/registry")
        yield {**done, "live": live, "spec": spec, "good": live.release(done["release"], spec)}
    finally:
        before.down(files=False)
        live.down()


def bad_release(world, kind: str) -> dict:
    """A release record for an image that no gate would have let through."""
    repo, live = world["repo"], world["live"]
    build_repo.git(repo, "checkout", "-q", "--detach", world["release"]["commit"])
    text = (repo / MART).read_text()
    assert WHERE in text
    build_repo.write(repo, {MART: text.replace(WHERE, BAD[kind], 1)})
    commit = build_repo.commit(repo)
    image = live.build(live.export(repo, commit, build_repo.CHANGE), "pipeline", commit, "claims_enrichment")
    return {**world["release"], "commit": commit, "digest": image.split("@")[1]}


def state(world) -> dict:
    live, names = world["live"], [o["name"] for o in world["spec"]["outputs"]]
    return {"snapshots": live.ask("snapshots"), "rows": {n: t["digest"] for n, t in live.ask("tables", *names).items()}, "images": live.running()}


def test_the_accepted_image_is_promoted(world):
    good = world["good"]
    print(json.dumps(good, indent=1))
    assert good["status"] == "promoted", good["problems"]
    assert good["metrics"] == good["shadow_metrics"] == world["release"]["metrics"]
    assert {i.split("@")[1] for i in state(world)["images"].values()} == {world["release"]["digest"]}


def test_a_bad_release_never_reaches_production(world):
    before = state(world)
    result = world["live"].release(bad_release(world, "everywhere"), world["spec"])
    print(json.dumps(result, indent=1))
    assert result["status"] == "refused" and any("row_reconciliation" in p for p in result["problems"])
    assert state(world) == before


def test_a_release_that_goes_wrong_in_production_is_undone(world):
    before = state(world)
    result = world["live"].release(bad_release(world, "only in production"), world["spec"])
    print(json.dumps(result, indent=1))
    # Without this, the release did no damage and the test would prove nothing.
    assert "marts.claims_enriched differs from what the shadow run produced" in result["problems"]
    assert result["status"] == "rolled back"
    assert state(world) == before


def test_an_image_that_staging_never_accepted_is_refused(world):
    before = state(world)
    result = world["live"].release({**world["release"], "digest": "sha256:" + "0" * 64}, world["spec"])
    assert result["status"] == "refused"
    other = bad_release(world, "everywhere")
    result = world["live"].release({**other, "commit": world["release"]["commit"]}, world["spec"])
    assert result["status"] == "refused" and "not built from the released commit" in result["problems"][0]
    assert state(world) == before
