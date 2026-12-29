"""A whole run up to G4, started the way the workflow starts it, with the real Claude Code and a scripted model.

The recorded runs skip Claude Code, and the live agent tests skip the factory. The first live run failed between the two.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading

import pytest
from conftest import ROOT
from factory_fixture import CHANGE
from fake_model import FakeModel, events, send_events, text, tool
from test_factory_run import f  # noqa: F401

from gates import workspace
from gates.gateway import Gateway, Ledger


def scripted(recording):
    """A model that writes each stage's recorded files, one per turn, and then answers in the stage's schema."""
    starts = {spec["prompt"].format(change=CHANGE): stage for stage, spec in workspace.STAGES.items()}

    def turn(handler, body):
        said = json.dumps(body["messages"], ensure_ascii=False)
        stage = next(s for prompt, s in starts.items() if prompt in said)
        folder = recording / f"{stage}-1"
        space = re.search(r"/tmp/agent-ws-\w+/work", said + json.dumps(body.get("system"))).group()
        written = [f for f in sorted((folder / "files").rglob("*")) if f.is_file()]
        done = sum(block.get("type") == "tool_use" for m in body["messages"] if isinstance(m["content"], list) for block in m["content"])
        if done < len(written):
            block = tool("Write", file_path=f"{space}/{written[done].relative_to(folder / 'files')}", content=written[done].read_text())
        elif done == len(written):
            block = tool("StructuredOutput", **json.loads((folder / "output.json").read_text())["structured"])
        else:
            block = text("done")
        send_events(handler, events([{**block, "id": f"toolu_{stage}_{done}".replace("-", "_")} if block["type"] == "tool_use" else block], model=body["model"]))
    return turn


def test_a_whole_run_with_the_real_claude_code_is_ready(f, tmp_path):  # noqa: F811
    missing = [name for name in ("claude", "bwrap", "socat") if not shutil.which(name)]
    if missing:
        pytest.skip(f"needs {missing}")
    private, door = tmp_path / "private", tmp_path / "door"
    private.mkdir(mode=0o700)
    door.mkdir()
    (private / "key").write_text("sk-ant-api-real-credential")
    (tmp_path / "evidence.json").write_text(json.dumps(f.evidence))
    # The gates run from inside the repository, as in the workflow, so hiding the repository also hides the gates that are running.
    for part in ("gates", "policy", "schemas", ".claude"):
        shutil.copytree(ROOT / part, f.repo / part, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "factory-manifest.yaml", f.repo)
    with FakeModel([None]) as model:
        play = scripted(f.recording)
        model.script = [lambda handler: play(handler, model.requests[-1])]
        with Gateway(door / "gw.sock", upstream=model.url, credential=private / "key", ledger=Ledger(private / "ledger.json", 25), log=private / "log.jsonl") as gw:
            threading.Thread(target=gw.serve_forever, daemon=True).start()
            run = subprocess.run([sys.executable, "-m", "gates.factory", "--change", CHANGE, "--base", f.head, "--evidence", str(tmp_path / "evidence.json"),
                                  "--state", str(f.state), "--adapter", "claude", "--socket", str(door / "gw.sock"), "--hide", str(private)],
                                 cwd=f.repo, capture_output=True, text=True, timeout=300)
            gw.shutdown()
    log = (private / "log.jsonl").read_text()
    assert run.returncode == 0, f"{run.stdout}\n{run.stderr}\n{log[-2000:]}"
    assert json.loads(run.stdout)["result"] == "ready" and '"refused"' not in log


def test_the_log_says_why_an_agent_failed_and_the_halt_does_not(f, capsys):  # noqa: F811
    shutil.rmtree(f.recording / "tests-1")
    out = f.run()
    assert "tests agent, attempt 1: \"no recording" in capsys.readouterr().err and "recording" not in json.dumps(out)
