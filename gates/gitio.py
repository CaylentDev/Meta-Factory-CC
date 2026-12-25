"""Git plumbing used by the gates. Reads objects, never the working tree, hooks or user config."""
import os
import subprocess


class GitError(RuntimeError):
    pass


def git(repo, *args, stdin: bytes | None = None, env: dict | None = None) -> bytes:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    clean.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    clean.update(env or {})
    run = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args], input=stdin, capture_output=True, env=clean)
    if run.returncode:
        raise GitError(run.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return run.stdout


def commit_sha(repo, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}").decode().strip()
