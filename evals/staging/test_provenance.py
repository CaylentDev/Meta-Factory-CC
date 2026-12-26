"""AC-12: staging runs exactly the commit and image that passed the earlier gates."""
import json

import build_repo

from gates import g5


def test_the_factory_reaches_staging_and_writes_a_release_record(done):
    assert done["outcome"]["result"] == "ready", done["outcome"]
    gates = [s["step"] for s in done["run"].steps if s["step"][0] in "Gr"]
    assert gates == ["G0", "red", "G1", "G1b", "G2", "G3", "G4", "G5", "ready"]
    record = done["release"]
    assert record["commit"] == done["outcome"]["head"] != done["base"]
    assert set(record["tables"]) == {"marts.claims_enriched", "marts.claims_quarantine"}
    print(json.dumps(record, indent=1))


def test_late_data_changed_rows_and_a_rerun_did_not(done):
    tables, name = done["seen"]["tables"], "marts.claims_enriched"
    assert tables["on_time"][name]["digest"] != tables["late"][name]["digest"] == tables["rerun"][name]["digest"]


def test_another_image_in_the_deployment_is_caught(done):
    """Someone moves the deployment to an image that G4 never saw."""
    cluster, seen = done["cluster"], dict(done["seen"])
    assert not g5.provenance(done["outcome"]["head"], seen)
    cluster.k("-n", "staging", "set", "image", "deploy/dagster", f"daemon={cluster.acceptance}")
    cluster.k("-n", "staging", "rollout", "status", "deploy/dagster", "--timeout=180s", timeout=240)
    seen["images"] = cluster.running()
    assert any("daemon runs" in p for p in g5.provenance(done["outcome"]["head"], seen))


def test_a_moved_tag_does_not_change_what_is_deployed(done):
    cluster = done["cluster"]
    work = cluster.state / "moved"
    work.mkdir()
    (work / "Dockerfile").write_text(f"FROM {cluster.acceptance}\nLABEL org.opencontainers.image.revision=moved\n")
    from gates.staging import sh
    tag = f"{done['seen']['image']}:{done['outcome']['head']}"
    sh("docker", "build", "-q", "-t", tag, work)
    sh("docker", "push", "-q", tag)
    assert cluster.revision(tag) == "moved"
    assert cluster.revision(f"{done['seen']['image']}@{done['release']['digest']}") == done["outcome"]["head"]


def test_the_recorded_agents_wrote_what_was_deployed(done):
    shown = build_repo.git(done["repo"], "show", f"{done['release']['commit']}:pipelines/claims_enrichment/definitions.py")
    assert shown.strip() == build_repo.files("pipeline")["pipelines/claims_enrichment/definitions.py"].strip()
