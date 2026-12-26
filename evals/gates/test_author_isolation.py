"""AC-06: each stage sees only the files on its list. The Test Author never sees an implementation."""
import json
import os

import pytest
from conftest import CHANGE, run_git

from gates import workspace
from gates.apply_patch import build_commit


@pytest.fixture
def planted(repo):
    for f in ("evals/claims_enrichment/test_ac01.py", "evals/gates/test_factory.py", "evals/reference/model.sql", f"{CHANGE}/plan.md", "fixtures/generate.py",
              "pipelines/claims_enrichment/secret_implementation.sql", "tests/unit/test_impl.py", "REVIEW.md"):
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        (repo / f).write_text(f"PLANTED {f}\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "plant")
    return repo


def files(folder):
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if not p.is_dir()}


def test_the_test_author_sees_no_implementation(planted, tmp_path):
    space = tmp_path / "ws"
    workspace.build(planted, "HEAD", "tests", CHANGE, space)
    assert files(space) == {f"{CHANGE}/spec.md", f"{CHANGE}/spec.yaml", "contracts/c.yaml", "evals/claims_enrichment/test_ac01.py", "fixtures/generate.py"}
    assert not (space / ".git").exists(), "history would show what the file list hides"


@pytest.mark.parametrize("stage", sorted(workspace.STAGES))
def test_no_stage_sees_the_factory_tests_gates_or_a_reference_answer(planted, tmp_path, stage):
    space = tmp_path / "ws"
    workspace.build(planted, "HEAD", stage, CHANGE, space)
    assert not [f for f in files(space) if f.startswith(("evals/gates", "evals/reference", "gates/", "policy/", ".github/"))]


def test_a_symlink_cannot_bring_a_hidden_file_in(planted, tmp_path):
    (planted / "contracts/link.yaml").symlink_to("../pipelines/claims_enrichment/secret_implementation.sql")
    run_git(planted, "add", "-A")
    run_git(planted, "commit", "-qm", "link")
    with pytest.raises(workspace.WorkspaceError):
        workspace.build(planted, "HEAD", "tests", CHANGE, tmp_path / "ws")


def test_every_agent_has_a_definition_and_reviewers_cannot_write():
    from gates.gateway import MODELS
    from gates.run_agent import definition
    for name, stage in workspace.STAGES.items():
        agent = definition(stage["agent"])
        assert agent["model"] in MODELS
        tools = set(agent["tools"].split(", "))
        assert tools <= {"Read", "Write", "Edit", "Bash", "Grep", "Glob"}
        if name.endswith("review"):
            assert stage["writable"] == [] and tools == {"Read", "Grep", "Glob"}


# Turning files back into a patch ---------------------------------------------------------------------------------

def collected(repo, tmp_path, stage, edit):
    space = tmp_path / "ws"
    workspace.build(repo, "HEAD", stage, CHANGE, space)
    edit(space)
    return workspace.collect(repo, "HEAD", stage, CHANGE, space)


def test_patch_carries_adds_edits_and_deletes_and_applies(planted, tmp_path):
    def edit(space):
        (space / "pipelines/claims_enrichment/new.sql").write_text("select 1\n")
        (space / "pipelines/claims_enrichment/model.sql").write_text("changed\n")
        (space / "pipelines/claims_enrichment/secret_implementation.sql").unlink()
        (space / "pipelines/claims_enrichment/.gitignore").write_text("*\n")  # must not hide anything from review
    patch = collected(planted, tmp_path, "build", edit)
    sha = build_commit(planted, "HEAD", patch, "build", CHANGE, "m")
    changed = dict(reversed(line.split("\t")) for line in run_git(planted, "diff", "--name-status", "HEAD", sha).splitlines())
    p = "pipelines/claims_enrichment"
    assert changed == {f"{p}/new.sql": "A", f"{p}/model.sql": "M", f"{p}/secret_implementation.sql": "D", f"{p}/.gitignore": "A"}


def test_files_the_stage_could_not_see_are_not_reported_as_deleted(planted, tmp_path):
    patch = collected(planted, tmp_path, "tests", lambda s: (s / "evals/claims_enrichment/test_ac02.py").write_text("x\n"))
    assert patch.count(b"diff --git") == 1 and b"test_ac02.py" in patch


def test_writes_outside_the_stage_are_left_behind(planted, tmp_path):
    def edit(space):
        (space / "evals/claims_enrichment/test_ac01.py").write_text("assert True\n")
        (space / f"{CHANGE}/spec.md").write_text("easier spec\n")
    assert collected(planted, tmp_path, "build", edit) == b""


def test_a_symlink_in_the_patch_is_refused_by_the_applier(planted, tmp_path):
    from gates.apply_patch import Rejected
    patch = collected(planted, tmp_path, "build", lambda s: os.symlink("/etc/passwd", s / "pipelines/claims_enrichment/l"))
    with pytest.raises(Rejected, match="not a regular file"):
        build_commit(planted, "HEAD", patch, "build", CHANGE, "m")


def test_collecting_adds_nothing_to_the_repository(planted, tmp_path):
    before = run_git(planted, "count-objects", "-v")
    collected(planted, tmp_path, "build", lambda s: (s / "pipelines/claims_enrichment/n").write_text("n"))
    assert run_git(planted, "count-objects", "-v") == before


# The replay adapter ----------------------------------------------------------------------------------------------

def test_replay_goes_through_the_same_steps(planted, tmp_path):
    from gates import run_agent
    recording = tmp_path / "rec" / "build-1"
    (recording / "files/pipelines/claims_enrichment").mkdir(parents=True)
    (recording / "files/pipelines/claims_enrichment/a.sql").write_text("select 1\n")
    (recording / "files/evals/claims_enrichment").mkdir(parents=True)
    (recording / "files/evals/claims_enrichment/test_ac01.py").write_text("cheat\n")
    (recording / "output.json").write_text(json.dumps({"message": "seen ZZPII-M00001", "structured": None}))
    kw = dict(stage="build", change=CHANGE, base="HEAD", adapter="replay", recording=tmp_path / "rec")
    assert run_agent.run(planted, out=tmp_path / "out", **kw)["status"] == "ok"
    patch = (tmp_path / "out/agent.patch").read_text()
    assert "a.sql" in patch and "cheat" not in patch
    assert "ZZPII" not in (tmp_path / "out/output.json").read_text()
    assert run_agent.run(planted, out=tmp_path / "out2", attempt=2, **kw)["status"] == "failed"
