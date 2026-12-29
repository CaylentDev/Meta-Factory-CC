"""Run one agent for one stage and hand back a patch and its final message.

    python -m gates.run_agent --stage build --change changes/<id> --base SHA --out DIR --adapter claude --socket GW.sock
    python -m gates.run_agent --stage build --change changes/<id> --base SHA --out DIR --adapter replay --recording DIR

``claude`` runs Claude Code, confined, against the model gateway. ``replay`` uses files recorded earlier, so the gates
can be checked again without a model. Both go through the same workspace, and the same patch applier afterwards.

DIR receives result.json, output.json and, for a stage that writes, agent.patch.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from gates import paths, workspace
from gates.gitio import GitError, commit_sha
from gates.redact import redact, redact_json
from gates.specdoc import SpecError, load_yaml

GATES = paths.ROOT / "gates"
AGENTS = paths.ROOT / ".claude/agents"
AGENT_USER = "factory-agent"
MAX_OUTPUT_TOKENS = 32000


class AgentFailed(RuntimeError):
    pass


def definition(name: str) -> dict:
    """An agent file as {name, description, tools, model, effort, prompt}."""
    found = re.fullmatch(r"---\n(.*?)\n---\n(.*)", (AGENTS / f"{name}.md").read_text(), re.S)
    if not found:
        raise AgentFailed(f"{name}.md has no frontmatter")
    meta = load_yaml(found[1])
    if set(meta) != {"name", "description", "tools", "model", "effort"} or meta["name"] != name:
        raise AgentFailed(f"{name}.md has missing or unknown fields")
    return {**meta, "prompt": found[2].strip()}


def plain_schema(text: str) -> str:
    """The schema without its own address. Claude Code tries to look up ``$schema`` and refuses to start."""
    return json.dumps({k: v for k, v in json.loads(text).items() if k not in ("$schema", "$id")})


def command(agent: dict, prompt: str, schema: str | None) -> list[str]:
    tools = agent["tools"].replace(" ", "")
    run = ["claude", "-p", prompt, "--output-format", "json", "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config",
           "--disable-slash-commands", "--permission-mode", "acceptEdits", "--tools", tools, "--model", agent["model"], "--effort", agent["effort"],
           "--append-system-prompt", agent["prompt"]]
    return run + (["--json-schema", plain_schema(schema)] if schema else [])


def run_claude(space: Path, stage: str, writable: list[str], prompt: str, *, socket, managed, hide, schema, timeout) -> dict:
    agent = definition(workspace.STAGES[stage]["agent"])
    home = tempfile.mkdtemp(prefix="agent-home-")
    try:
        for folder in [home, *(space / d for d in workspace.writable_dirs(writable))]:
            subprocess.run(["chown", "-R", f"{AGENT_USER}:", str(folder)], check=True)
        env = {"PATH": os.environ["PATH"], "HOME": home, "TMPDIR": home, "LANG": "C.UTF-8", "FACTORY_ROOT": str(space),
               "FACTORY_ALLOWED": json.dumps(writable), "ANTHROPIC_BASE_URL": "http://127.0.0.1:8787",
               # Claude Code wants a key to be set. The real credential is on the gateway's side.
               "ANTHROPIC_API_KEY": "held-by-the-gateway", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
               "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT_TOKENS)}
        confine = [str(GATES / "run_confined.sh"), "--gateway", str(socket), "--managed", str(managed)]
        for folder in hide:
            confine += ["--hide", str(folder)]
        confine += [] if writable else ["--read-only"]
        try:
            run = subprocess.run([*confine, str(space), AGENT_USER, *workspace.writable_dirs(writable), "--", *command(agent, prompt, schema)],
                                 env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AgentFailed(f"no result after {timeout} seconds") from None
    finally:
        shutil.rmtree(home, ignore_errors=True)
    try:
        said = json.loads(run.stdout)
    except ValueError:
        raise AgentFailed(f"exit code {run.returncode}, no result: {redact(run.stderr[-500:])[0]}") from None
    # With a schema, the answer is the arguments of a last tool call.
    ends = (None, "end_turn", "tool_use") if schema else (None, "end_turn")
    if run.returncode or said.get("is_error") or said.get("subtype") != "success" or said.get("stop_reason") not in ends:
        raise AgentFailed(f"exit code {run.returncode}, {said.get('subtype')}, {said.get('stop_reason')}: {redact(str(said.get('result'))[:500])[0]}")
    if schema and not isinstance(said.get("structured_output"), dict):
        raise AgentFailed("no structured output")
    return {"message": said.get("result"), "structured": said.get("structured_output"), "turns": said.get("num_turns")}


def run_replay(space: Path, recording: Path) -> dict:
    """Copy recorded files over the workspace, then return the recorded message."""
    if not recording.is_dir():
        raise AgentFailed("no recording for this stage and attempt")
    if (recording / "files").is_dir():
        shutil.copytree(recording / "files", space, dirs_exist_ok=True, symlinks=True)
    said = recording / "output.json"
    return json.loads(said.read_text()) if said.is_file() else {"message": None, "structured": None}


def run(repo, *, stage: str, change: str, base: str, out, adapter: str, attempt: int = 1, inputs=(), recording=None, socket=None,
        managed=GATES, hide=(), schema: str | None = None, timeout: int = 3600) -> dict:
    out, base, change = Path(out), commit_sha(repo, base), change.rstrip("/")
    out.mkdir(parents=True, exist_ok=True)
    result = {"stage": stage, "agent": workspace.STAGES[stage]["agent"], "adapter": adapter, "attempt": attempt, "base": base, "status": "failed"}
    holder = Path(tempfile.mkdtemp(prefix="agent-ws-"))
    holder.chmod(0o755)
    space = holder / "work"
    try:
        spec = workspace.read_spec(repo, base, change)
        writable = workspace.patterns("writable", stage, change, spec)
        result["visible_files"] = len(workspace.build(repo, base, stage, change, space))
        for name, data in inputs:
            workspace.add_input(space, name, redact(data.decode("utf-8", errors="replace"))[0].encode())
        if adapter == "claude":
            prompt = workspace.STAGES[stage]["prompt"].format(change=change)
            said = run_claude(space, stage, writable, prompt, socket=socket, managed=managed, schema=schema, timeout=timeout,
                              hide=[Path(repo).resolve(), out.resolve(), *hide])
        else:
            said = run_replay(space, Path(recording) / f"{stage}-{attempt}")
        (out / "output.json").write_text(json.dumps(redact_json(said)[0], indent=2) + "\n")
        if writable:
            try:
                patch = workspace.collect(repo, base, stage, change, space)
            except GitError as exc:
                raise AgentFailed(f"its files cannot be made into a patch: {redact(str(exc))[0]}") from None
            (out / "agent.patch").write_bytes(patch)
        result["status"] = "ok"
    except AgentFailed as exc:
        result["reason"] = str(exc)
    finally:
        workspace.remove(holder)
        (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--stage", choices=sorted(workspace.STAGES), required=True)
    ap.add_argument("--change", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--adapter", choices=["claude", "replay"], required=True)
    ap.add_argument("--attempt", type=int, default=1)
    ap.add_argument("--input", action="append", default=[], metavar="NAME=FILE", help="extra file the agent can read in .factory/")
    ap.add_argument("--recording")
    ap.add_argument("--socket")
    ap.add_argument("--hide", action="append", default=[])
    ap.add_argument("--schema", help="JSON Schema file for the final message")
    ap.add_argument("--timeout", type=int, default=3600)
    args = ap.parse_args(argv)
    if (args.adapter == "claude") != bool(args.socket) or (args.adapter == "replay") != bool(args.recording):
        ap.error("claude needs --socket, replay needs --recording")
    try:
        inputs = [(name, Path(file).read_bytes()) for name, _, file in (i.partition("=") for i in args.input)]
        result = run(args.repo, stage=args.stage, change=args.change, base=args.base, out=args.out, adapter=args.adapter, attempt=args.attempt,
                     inputs=inputs, recording=args.recording, socket=args.socket, hide=args.hide, timeout=args.timeout,
                     schema=Path(args.schema).read_text() if args.schema else None)
    except (OSError, ValueError, GitError, SpecError) as exc:
        print(f"agent run failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
