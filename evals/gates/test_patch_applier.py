"""AC-05, and layer 3 of AC-03: only an in-scope patch of regular files becomes a commit."""
import os

import pytest
from conftest import CHANGE, ROOT, run_git

from gates import apply_patch, paths
from gates.apply_patch import Rejected, build_commit


def patch_from(repo, edit, *diff_args):
    """The binary diff an agent would hand over after ``edit``; the repository is restored afterwards."""
    edit(repo)
    run_git(repo, "add", "-A", "-f")
    out = run_git(repo, "diff", "--cached", "--binary", *diff_args).encode()
    run_git(repo, "reset", "-q", "--hard")
    return out


def submit(repo, patch, mode="build", change=CHANGE):
    return build_commit(repo, "HEAD", patch, mode, change, "msg")


def write(path, text="changed\n"):
    def edit(repo):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    return edit


def test_in_scope_patch_becomes_a_commit(repo):
    head = run_git(repo, "rev-parse", "HEAD").strip()
    sha = submit(repo, patch_from(repo, write("pipelines/claims_enrichment/new.sql")))
    assert run_git(repo, "diff", "--name-only", head, sha).split() == ["pipelines/claims_enrichment/new.sql"]
    assert run_git(repo, "log", "-1", "--format=%an|%P", sha).strip() == f"factory-builder[bot]|{head}"
    assert run_git(repo, "rev-parse", "HEAD").strip() == head, "the applier must not move a branch"


@pytest.mark.parametrize("path", [
    "evals/test_a.py", "evals/new.py", "contracts/c.yaml", "policy/p.rego", "gates/x.py", "infra/main.tf",
    ".github/workflows/w.yml", ".github/workflows/new.yml", ".github/CODEOWNERS", ".claude/settings.json",
    "REVIEW.md", "bands.yaml", ".copier-answers.yml", ".factory-lock.yaml", "factory-manifest.yaml",
    "verify.sh", f"{CHANGE}/spec.md", f"{CHANGE}/plan.md", "EVALS/test_a.py", "Contracts/c.yaml",
])
def test_protected_path_is_refused(repo, path):
    with pytest.raises(Rejected, match="protected by"):
        submit(repo, patch_from(repo, write(path)))


@pytest.mark.parametrize("path", ["docs/readme.md", "pipelines/other/x.sql", "Pipelines/claims_enrichment/x.sql", "setup.py"])
def test_unlisted_path_is_refused(repo, path):
    with pytest.raises(Rejected, match="outside the allowed paths"):
        submit(repo, patch_from(repo, write(path)))


def test_one_bad_file_refuses_the_whole_patch(repo):
    def edit(r):
        write("pipelines/claims_enrichment/ok.sql")(r)
        write("evals/test_a.py")(r)
    with pytest.raises(Rejected, match="evals/test_a.py"):
        submit(repo, patch_from(repo, edit))


def test_deleting_a_locked_file_is_refused(repo):
    with pytest.raises(Rejected, match="protected by"):
        submit(repo, patch_from(repo, lambda r: (r / "evals/test_a.py").unlink()))


@pytest.mark.parametrize("args", [(), ("-M",)], ids=["plain", "rename-headers"])
@pytest.mark.parametrize("src,dst", [
    ("evals/test_a.py", "pipelines/claims_enrichment/test_a.py"),
    ("pipelines/claims_enrichment/model.sql", "evals/model.sql"),
])
def test_renames_across_the_boundary_are_refused(repo, src, dst, args):
    with pytest.raises(Rejected, match="protected by"):
        submit(repo, patch_from(repo, lambda r: (r / src).rename(r / dst), *args))


def test_symlink_is_refused(repo):
    link = lambda r: (r / "pipelines/claims_enrichment/link").symlink_to("../../evals")
    with pytest.raises(Rejected, match="120000"):
        submit(repo, patch_from(repo, link))


def test_replacing_an_allowed_folder_with_a_symlink_is_refused(repo):
    def edit(r):
        (r / "tests/unit/test_u.py").unlink()
        (r / "tests/unit").rmdir()
        (r / "tests/unit").symlink_to("../evals")
    with pytest.raises(Rejected):
        submit(repo, patch_from(repo, edit))


def test_executable_bit_is_refused(repo):
    with pytest.raises(Rejected, match="100755"):
        submit(repo, patch_from(repo, lambda r: os.chmod(r / "pipelines/claims_enrichment/model.sql", 0o755)))


def test_submodule_is_refused(repo):
    patch = (b"diff --git a/pipelines/claims_enrichment/sub b/pipelines/claims_enrichment/sub\nnew file mode 160000\n"
             b"index 0000000..1111111\n--- /dev/null\n+++ b/pipelines/claims_enrichment/sub\n@@ -0,0 +1 @@\n"
             b"+Subproject commit " + b"1" * 40 + b"\n")
    with pytest.raises(Rejected):
        submit(repo, patch)


@pytest.mark.parametrize("name", ["pipelines/claims_enrichment/../../evals/x.py", "/etc/passwd", ".git/hooks/pre-commit",
                                  "pipelines/claims_enrichment/.git/config"])
def test_hand_written_escape_paths_are_refused(repo, name):
    patch = f"diff --git a/{name} b/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1 @@\n+x\n".encode()
    with pytest.raises(Rejected):
        submit(repo, patch)


def test_control_characters_in_a_name_are_refused(repo):
    with pytest.raises(Rejected, match="control or invisible"):
        submit(repo, patch_from(repo, write("pipelines/claims_enrichment/a\nb.sql")))


@pytest.mark.parametrize("patch,reason", [(b"", "empty"), (b"not a patch", "does not apply"), (b"x" * 2_000_001, "limit")])
def test_unusable_patches_are_refused(repo, patch, reason):
    with pytest.raises(Rejected, match=reason):
        submit(repo, patch)


def test_scope_comes_from_the_base_commit_not_the_patch(repo):
    def edit(r):
        spec = r / CHANGE / "spec.md"
        spec.write_text(spec.read_text().replace("  - tests/unit/**\n", "  - docs/**\n"))
        write("docs/readme.md")(r)
    with pytest.raises(Rejected) as err:
        submit(repo, patch_from(repo, edit))
    assert "docs/readme.md: outside" in str(err.value) and "spec.md: protected" in str(err.value)


@pytest.mark.parametrize("mode,good,bad", [
    ("tests", "evals/claims_enrichment/new.py", "pipelines/claims_enrichment/x.sql"),
    ("tests", "contracts/new.yaml", "evals/gates/test_lock.py"),
    ("plan", f"{CHANGE}/plan.md", f"{CHANGE}/spec.md"),
    ("spec", f"{CHANGE}/spec.md", "evals/new.py"),
])
def test_each_mode_has_its_own_scope(repo, mode, good, bad):
    assert submit(repo, patch_from(repo, write(good)), mode)
    with pytest.raises(Rejected, match="outside the allowed paths"):
        submit(repo, patch_from(repo, write(bad)), mode)


@pytest.mark.parametrize("change", ["changes", "changes/a/b", "evals/x", "changes/..", "../changes/x"])
def test_change_folder_must_be_a_change_folder(repo, change):
    with pytest.raises(Rejected, match="not a change folder"):
        build_commit(repo, "HEAD", b"x", "spec", change, "m")


def test_no_pipeline_can_take_a_folder_of_the_factorys_own_tests(repo):
    """A change called 0003-production would otherwise let the Test Author rewrite the tests of production itself."""
    ours = {f.name for f in (ROOT / "evals").iterdir() if f.is_dir() and f.name != "__pycache__"} - {paths.slug(f"changes/{f.name}") for f in (ROOT / "changes").iterdir()}
    assert ours <= set(paths.RESERVED) and {"production", "reference"} <= ours
    for name in paths.RESERVED:
        with pytest.raises(ValueError, match="not a change folder for a pipeline"):
            submit(repo, patch_from(repo, write(f"evals/{name}/test_x.py")), "tests", change=f"changes/0003-{name}")


def test_cli_reports_and_fails(repo, tmp_path, capsys):
    p = tmp_path / "a.patch"
    p.write_bytes(patch_from(repo, write("evals/test_a.py")))
    args = ["--repo", str(repo), "--base", "HEAD", "--patch", str(p), "--mode", "build", "--change", CHANGE, "--message", "m"]
    assert apply_patch.main(args) == 1
    assert "rejected: evals/test_a.py: protected by evals/**" in capsys.readouterr().err
