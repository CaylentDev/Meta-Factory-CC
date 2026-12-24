"""PreToolUse hook: refuse file-tool writes outside the agent's allowed paths.

Installed by root from managed settings, with FACTORY_ROOT and FACTORY_ALLOWED set by the job. Exit 2 blocks the
call. Any doubt also exits 2. It gives the agent a quick, readable refusal; read-only mounts and the patch applier
are what hold if this is bypassed.
"""
import json
import os
import sys
from pathlib import Path

WRITE_TOOLS = {"Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}


def decide(event: dict, root: str, allowed: list[str]) -> str | None:
    """The reason to block, or None."""
    tool = event["tool_name"]
    if tool not in WRITE_TOOLS:
        return None
    target = event["tool_input"][WRITE_TOOLS[tool]]
    if not isinstance(target, str) or not target:
        return "no file path given"
    base = Path(root).resolve(strict=True)
    # resolve() follows symlinks, so a link inside an allowed folder is judged by where it points.
    real = (Path(target) if os.path.isabs(target) else Path(event.get("cwd") or base) / target).resolve()
    if not real.is_relative_to(base):
        return f"{target} is outside the workspace"
    rel = real.relative_to(base).as_posix()
    for pattern in allowed:
        if rel == pattern or (pattern.endswith("/**") and rel.startswith(pattern[:-2])):
            return None
    return f"{rel} is locked or protected. You may write only: {', '.join(allowed)}. If a locked test looks wrong, stop and say so."


def main() -> int:
    try:
        allowed = json.loads(os.environ["FACTORY_ALLOWED"])
        if not isinstance(allowed, list) or not all(isinstance(p, str) for p in allowed):
            raise ValueError("FACTORY_ALLOWED must be a JSON list of strings")
        reason = decide(json.load(sys.stdin), os.environ["FACTORY_ROOT"], allowed)
    except Exception as exc:  # fail closed on anything
        reason = f"path guard could not decide ({type(exc).__name__}: {exc})"
    if reason:
        print(f"Blocked: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
