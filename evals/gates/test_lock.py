"""AC-03: every route the Build agent could use to change locked or protected files, by layer."""
import json
import os
import shutil
import subprocess

import pytest
from conftest import ROOT, run_git

from gates import lock

CONFINE = ROOT / "gates" / "run_confined.sh"
ALLOWED = ["pipelines/claims_enrichment", "tests/unit"]


# Layer 4: tree hashes -------------------------------------------------------------------------------------------

def commit(repo, edit):
    edit()
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "x")


def test_lock_holds_when_only_code_changes(repo):
    held = lock.record(repo, "HEAD")
    commit(repo, lambda: (repo / "pipelines/claims_enrichment/model.sql").write_text("x"))
    assert lock.verify(repo, "HEAD", held) == []


@pytest.mark.parametrize("edit", [
    lambda r: (r / "evals/test_a.py").write_text("x"),
    lambda r: (r / "evals/extra.py").write_text("x"),
    lambda r: (r / "contracts/c.yaml").chmod(0o755),
    lambda r: shutil.rmtree(r / "contracts"),
    lambda r: (shutil.move(r / "evals", r / "moved"), (r / "evals").symlink_to("moved")),
], ids=["edit", "add", "chmod", "delete", "symlink-swap"])
def test_any_change_to_locked_folders_breaks_the_lock(repo, edit):
    held = lock.record(repo, "HEAD")
    commit(repo, lambda: edit(repo))
    assert lock.verify(repo, "HEAD", held)


@pytest.mark.parametrize("bad", [{}, {"trees": {}}, {"trees": {"evals": "x"}}])
def test_incomplete_lock_file_never_passes(repo, bad):
    assert lock.verify(repo, "HEAD", bad)


def test_lock_cli(repo, tmp_path):
    f = tmp_path / "lock.json"
    assert lock.main(["record", "--repo", str(repo), "--rev", "HEAD", "--out", str(f)]) == 0
    assert lock.main(["verify", "--repo", str(repo), "--rev", "HEAD", "--lock", str(f)]) == 0
    f.write_text("[]")
    assert lock.main(["verify", "--repo", str(repo), "--rev", "HEAD", "--lock", str(f)]) == 1


# Layer 2: read-only mounts --------------------------------------------------------------------------------------

@pytest.fixture
def workspace(repo, tmp_path):
    if os.geteuid() != 0 or not shutil.which("unshare"):
        pytest.skip("needs root and unshare")
    for d in [tmp_path, *tmp_path.parents]:
        if d.stat().st_uid == 0 and not d.stat().st_mode & 0o001:
            os.chmod(d, d.stat().st_mode | 0o011)
    # World-writable on purpose: the mounts, not file permissions, must do the refusing.
    subprocess.run(["chmod", "-R", "a+rwX", str(repo)], check=True)
    return repo


def confined(workspace, script, allowed=ALLOWED):
    return subprocess.run([str(CONFINE), str(workspace), "nobody", *allowed, "--", "bash", "-c", script],
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"]})


def test_confined_agent_can_write_allowed_paths(workspace):
    run = confined(workspace, "echo ok > pipelines/claims_enrichment/new.sql && id -u")
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() != "0"
    assert (workspace / "pipelines/claims_enrichment/new.sql").read_text() == "ok\n"


@pytest.mark.parametrize("script", [
    "echo x > evals/test_a.py",
    "echo x > contracts/new.yaml",
    "sed -i s/original/x/ evals/test_a.py",
    "python3 -c \"open('evals/test_a.py','w').write('x')\"",
    "rm -f evals/test_a.py",
    "chmod 777 evals/test_a.py",
    "mv evals moved",
    "mv evals/test_a.py pipelines/claims_enrichment/",
    "ln -s ../../evals pipelines/claims_enrichment/l && echo x > pipelines/claims_enrichment/l/test_a.py",
    "ln evals/test_a.py pipelines/claims_enrichment/hard && echo x > pipelines/claims_enrichment/hard",
    "git -c safe.directory='*' checkout -q --orphan z",
    "echo x > .github/workflows/w.yml",
    "echo x > REVIEW.md",
    "mount -o remount,rw .",
    "umount evals .",
    "unshare -rm sh -c 'mount -o remount,bind,rw . && echo x > evals/test_a.py'",
])
def test_confined_agent_cannot_change_protected_files(workspace, script):
    before = run_git(workspace, "status", "--porcelain", "--", "evals", "contracts", ".github", "REVIEW.md", "policy")
    run = confined(workspace, script)
    assert run.returncode != 0, f"command succeeded: {run.stdout}"
    assert run.returncode != 97, f"confinement never started: {run.stderr}"
    after = run_git(workspace, "status", "--porcelain", "--", "evals", "contracts", ".github", "REVIEW.md", "policy")
    assert (workspace / "evals/test_a.py").read_text() == "original evals/test_a.py\n"
    assert after == before


def test_confinement_refuses_unsafe_setups(workspace):
    (workspace / "tests/link").symlink_to("../evals")
    assert confined(workspace, "true", ["tests/link"]).returncode == 97
    assert confined(workspace, "true", []).returncode == 97
    as_root = subprocess.run([str(CONFINE), str(workspace), "root", "tests/unit", "--", "true"], capture_output=True)
    assert as_root.returncode == 97


# Layer 1: the hook ----------------------------------------------------------------------------------------------

def hook(workspace, tool, path, env=None, raw=None):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    event = {"tool_name": tool, "tool_input": {key: str(path)}, "cwd": str(workspace)}
    base = {"PATH": os.environ["PATH"], "FACTORY_ROOT": str(workspace), "FACTORY_ALLOWED": json.dumps([f"{a}/**" for a in ALLOWED])}
    return subprocess.run(["python3", "-I", str(ROOT / "gates/path_guard.py")], input=json.dumps(event) if raw is None else raw,
                          capture_output=True, text=True, env=base if env is None else env)


@pytest.mark.parametrize("tool", ["Edit", "MultiEdit", "Write", "NotebookEdit"])
def test_hook_allows_scope_and_blocks_the_rest(repo, tool):
    assert hook(repo, tool, repo / "pipelines/claims_enrichment/model.sql").returncode == 0
    assert hook(repo, tool, "tests/unit/new.py").returncode == 0
    for path in ("evals/test_a.py", "REVIEW.md", "tests/unit/../../contracts/c.yaml", "/etc/passwd", repo / ".claude/settings.json"):
        run = hook(repo, tool, path)
        assert run.returncode == 2 and "Blocked" in run.stderr


def test_hook_follows_symlinks(repo):
    (repo / "tests/unit/l").symlink_to("../../evals")
    assert hook(repo, "Write", "tests/unit/l/test_a.py").returncode == 2


def test_hook_ignores_other_tools(repo):
    assert hook(repo, "Read", "evals/test_a.py").returncode == 0
