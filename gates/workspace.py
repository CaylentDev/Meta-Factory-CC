"""Give an agent a folder with only what its stage may see, and turn what it wrote into a patch.

What each stage sees is a list of allowed paths in policy/data/stages.json, so a new file in the repository stays hidden
until someone lists it. The folder is exported from a commit and has no git history to read hidden files from.
"""
import json
import os
import shutil
import tempfile
from pathlib import Path

from gates import paths
from gates.gitio import git
from gates.specdoc import frontmatter, load_yaml

STAGES = json.loads((paths.ROOT / "policy/data/stages.json").read_text())


class WorkspaceError(ValueError):
    pass


def read_spec(repo, base: str, change: str) -> dict:
    return load_yaml(frontmatter(git(repo, "show", f"{base}:{change}/spec.md").decode()))


def patterns(kind: str, stage: str, change: str, spec: dict) -> list[str]:
    """The stage's visible or writable patterns, filled in for this change."""
    change, out = change.rstrip("/"), []
    for pattern in STAGES[stage][kind]:
        if pattern == "{allowed}":
            out += spec["allowed_paths"]
        else:
            out.append(pattern.format(change=change, slug=paths.slug(change)))
    return out


def _tree(repo, base: str):
    """(mode, object, path) for every file in the commit."""
    for line in git(repo, "ls-tree", "-r", "-z", "--full-tree", base).split(b"\0")[:-1]:
        meta, name = line.split(b"\t", 1)
        mode, _, sha = meta.decode().split()
        yield mode, sha, name.decode("utf-8", errors="surrogateescape")


def writable_dirs(writable: list[str]) -> list[str]:
    """The folders to mount writable. A single writable file needs its folder; the hook and the applier narrow it."""
    return sorted({p[:-3] if p.endswith("/**") else p.rsplit("/", 1)[0] for p in writable})


def build(repo, base: str, stage: str, change: str, dest) -> list[str]:
    """Write the stage's files to ``dest`` and return their paths."""
    dest, spec = Path(dest), read_spec(repo, base, change)
    visible, writable = patterns("visible", stage, change, spec), patterns("writable", stage, change, spec)
    dest.mkdir(parents=True)
    shown = []
    for mode, sha, path in _tree(repo, base):
        if not paths.match_any(path, visible):
            continue
        if mode not in ("100644", "100755") or paths.problem(path):
            raise WorkspaceError(f"{path!r} is not a regular file")
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git(repo, "cat-file", "blob", sha))
        shown.append(path)
    for folder in writable_dirs(writable):
        (dest / folder).mkdir(parents=True, exist_ok=True)
    return shown


def collect(repo, base: str, stage: str, change: str, workspace) -> bytes:
    """A patch of the writable paths only. The patch applier still decides whether any of it is accepted."""
    writable = patterns("writable", stage, change, read_spec(repo, base, change))
    if not writable:
        return b""
    workspace = Path(workspace).resolve(strict=True)
    git_dir = git(repo, "rev-parse", "--absolute-git-dir").decode().strip()
    with tempfile.TemporaryDirectory() as scratch:
        # New objects go to a scratch store, so an agent's files never enter the real repository unchecked.
        objects = Path(scratch, "objects")
        objects.mkdir()
        env = {"GIT_DIR": git_dir, "GIT_WORK_TREE": str(workspace), "GIT_INDEX_FILE": f"{scratch}/index",
               "GIT_OBJECT_DIRECTORY": str(objects), "GIT_ALTERNATE_OBJECT_DIRECTORIES": f"{git_dir}/objects", "GIT_LITERAL_PATHSPECS": "1"}
        git(workspace, "read-tree", base, env=env)
        for pattern in writable:
            path = pattern[:-3] if pattern.endswith("/**") else pattern
            if os.path.lexists(workspace / path) or git(repo, "ls-tree", base, "--", path):
                git(workspace, "add", "-A", "-f", "--", path, env=env)
        return git(workspace, "diff", "--cached", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv", base, env=env)


def add_input(workspace, name: str, data: bytes):
    """Put a file such as a failure report where the agent can read it, outside everything that is collected."""
    if "/" in name or name.startswith("."):
        raise WorkspaceError(f"{name!r} is not a plain file name")
    folder = Path(workspace, ".factory")
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(data)


def remove(workspace):
    shutil.rmtree(workspace, ignore_errors=True)
