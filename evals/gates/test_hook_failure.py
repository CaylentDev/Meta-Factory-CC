"""AC-04: a hook that cannot decide blocks. The crash, hang and missing-file cases also depend on Claude Code
honoring ``onFailure: block``; test_live_hook_failure.py proves that with the real CLI (plan task T6)."""
import json

import pytest
from conftest import ROOT
from test_lock import hook

SETTINGS = json.loads((ROOT / "gates/managed-settings.json").read_text())


@pytest.mark.parametrize("raw", ["", "{", "[]", "{}", '{"tool_name":"Write"}', '{"tool_name":"Write","tool_input":{}}',
                                 '{"tool_name":"Write","tool_input":{"file_path":7}}', '{"tool_name":"Write","tool_input":{"file_path":""}}'])
def test_malformed_event_blocks(repo, raw):
    assert hook(repo, "Write", "x", raw=raw).returncode == 2


@pytest.mark.parametrize("env", [{}, {"FACTORY_ROOT": "/nonexistent", "FACTORY_ALLOWED": "[]"},
                                 {"FACTORY_ROOT": "/tmp", "FACTORY_ALLOWED": "evals"}, {"FACTORY_ROOT": "/tmp", "FACTORY_ALLOWED": '"x"'}])
def test_misconfigured_hook_blocks(repo, env):
    assert hook(repo, "Write", "x", env={"PATH": "/usr/bin:/bin:/usr/local/bin", **env}).returncode == 2


def test_every_managed_hook_fails_closed():
    groups = SETTINGS["hooks"]["PreToolUse"]
    commands = [h for g in groups for h in g["hooks"]]
    assert commands and all(h["onFailure"] == "block" and h["timeout"] <= 30 for h in commands)


def test_every_file_tool_is_matched():
    from gates.path_guard import WRITE_TOOLS
    matched = {t for g in SETTINGS["hooks"]["PreToolUse"] for t in g["matcher"].split("|")}
    assert matched == set(WRITE_TOOLS)


def test_project_settings_cannot_replace_the_policy():
    assert SETTINGS["allowManagedHooksOnly"] is True
    assert SETTINGS["allowManagedPermissionRulesOnly"] is True
    assert SETTINGS["permissions"]["disableBypassPermissionsMode"] == "disable"
    box = SETTINGS["sandbox"]
    assert box["enabled"] and box["failIfUnavailable"] and not box["allowUnsandboxedCommands"]
