"""Approval evidence, publishing, the merge check and the control proof, against a GitHub that lives in memory."""
import base64
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml
from conftest import CHANGE, ROOT, run_git
from factory_fixture import CHANGE as TINY
from factory_fixture import Factory

from gates import controls, g0, g5, github, lock, merge_check, model_token, propose, publish, start

OWNER = "BreakthruDevelopment"
WORKFLOWS = {f.stem: yaml.safe_load(f.read_text()) for f in (ROOT / ".github/workflows").glob("*.y*ml")}


class Hub:
    """Answers from a table of {"METHOD path": reply}. A reply that is a number is an error."""

    repository = "CaylentDev/Meta-Factory-CC"

    def __init__(self, replies=()):
        self.replies, self.calls = dict(replies), []

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        reply = self.replies.get(f"{method} {path}", {"number": 5, "id": 9, "sha": "f" * 40} if method == "POST" else 404)
        if isinstance(reply, int):
            raise github.ApiError(reply, "no")
        return reply

    def pages(self, path):
        return self.call("GET", path)


# Approval evidence ------------------------------------------------------------------------------------------------

def write_spec(repo, change, status):
    (repo / change).mkdir(parents=True, exist_ok=True)
    (repo / change / "spec.md").write_text(f"---\nstatus: {status}\n---\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", status)
    return run_git(repo, "rev-parse", "HEAD").strip()


def test_only_a_newly_approved_spec_starts_a_run(repo):
    a = run_git(repo, "rev-parse", "HEAD").strip()
    b = write_spec(repo, "changes/0008-x", "draft")
    c = write_spec(repo, "changes/0008-x", "approved")
    d = write_spec(repo, "changes/0001-golden-batch-elt", "approved")
    assert start.approved_change(repo, a, b) is None
    assert start.approved_change(repo, b, c) == "changes/0008-x"
    assert start.approved_change(repo, c, d) is None, "the factory does not build itself"
    e = write_spec(repo, "changes/0009-y", "approved")
    with pytest.raises(start.NoStart, match="2 specs"):
        start.approved_change(repo, b, e)
    with pytest.raises(start.NoStart, match="no earlier commit"):
        start.approved_change(repo, "0" * 40, c)


def pull(**changes):
    return {"number": 12, "merged_at": "2026-12-26", "merge_commit_sha": "m", "base": {"ref": "main"}, "head": {"sha": "h"}, "user": {"login": github.bot("builder")}, **changes}


def said(who, state, sha="h"):
    return {"user": {"login": who}, "state": state, "commit_id": sha}


def gathered(*reviews, **changes):
    return start.evidence(Hub({"GET commits/m/pulls": [pull(**changes)], "GET pulls/12/reviews": list(reviews)}), "m")


def test_evidence_holds_the_latest_word_of_each_reviewer():
    found = gathered(said(OWNER, "CHANGES_REQUESTED"), said(OWNER, "APPROVED"), said(OWNER, "COMMENTED"), said("x", "APPROVED"), said("x", "DISMISSED"))
    assert found == {"pull": 12, "author": github.bot("builder"), "head_sha": "h", "approvals": [{"login": OWNER, "commit_sha": "h"}]}
    spec, manifest = {"owners": {"product_owner": "Michael"}, "staging_data": "synthetic"}, {"staging_data": "synthetic"}
    assert g0.approvals(spec, found, manifest) == []
    refused = [gathered(said(OWNER, "APPROVED", "older")), gathered(said(OWNER, "APPROVED"), said(OWNER, "CHANGES_REQUESTED")),
               gathered(said(github.bot("test-author"), "APPROVED")), gathered(said(OWNER, "APPROVED"), user={"login": OWNER}), gathered()]
    assert all(g0.approvals(spec, e, manifest) for e in refused)


@pytest.mark.parametrize("changes", [{"merged_at": None}, {"base": {"ref": "other"}}, {"merge_commit_sha": "another"}])
def test_a_commit_that_no_pull_request_produced_starts_nothing(changes):
    with pytest.raises(start.NoStart):
        gathered(**changes)


# Publishing -------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    """One finished run on the two-criterion pipeline."""
    if os.geteuid() != 0 or not shutil.which("unshare") or "factory-agent" not in {u.pw_name for u in pwd.getpwall()}:
        pytest.skip("needs root and the user factory-agent")
    folder = tmp_path_factory.mktemp("run")
    for d in [folder, *folder.parents]:
        if d.stat().st_uid == 0 and not d.stat().st_mode & 0o001:
            os.chmod(d, d.stat().st_mode | 0o011)
    f = Factory(folder)
    out = f.run()
    assert out["result"] == "ready", out
    f.done = out["head"]
    return f


@pytest.fixture
def ran(finished, tmp_path):
    """A copy of that run, with the release record that staging would have written."""
    f = SimpleNamespace(repo=tmp_path / "repo", state=tmp_path / "state", tmp=tmp_path, head=finished.head, done=finished.done)
    shutil.copytree(finished.repo, f.repo)
    shutil.copytree(finished.state, f.state)
    record(f)
    return f


def record(f, **changes):
    (f.state / "staging").mkdir(exist_ok=True)
    locked = json.loads((f.state / "lock.json").read_text())
    release = {"commit": f.done, "change": TINY, "spec_id": "0007-tiny", "digest": "sha256:" + "b" * 64, "metrics": {"match_rate": 1.0}, "slos": {"success_rate": 1.0},
               "lock_sha256": g5.lock_digest(locked), **changes}
    (f.state / "staging/release.json").write_text(json.dumps(release))


def check(f):
    return publish.verify(f.repo, f.state, TINY, f.head)


def test_a_good_run_is_published_by_the_right_identities(ran, monkeypatch):
    found = check(ran)
    assert found["head"] == ran.done and run_git(ran.repo, "log", "-1", "--format=%an", found["tests"]).strip() == "factory-test-author[bot]"
    remote = ran.tmp / "remote/CaylentDev/Meta-Factory-CC.git"
    run_git(ran.tmp, "init", "-q", "--bare", str(remote))
    monkeypatch.setenv("GITHUB_SERVER_URL", f"file://{ran.tmp}/remote")
    api = github.Api("t", "CaylentDev/Meta-Factory-CC")
    api.push(ran.repo, found["tests"], "factory/run-1")
    api.push(ran.repo, found["head"], "factory/run-1")
    assert run_git(remote, "rev-parse", "factory/run-1").strip() == ran.done
    with pytest.raises(Exception, match="rejected|fast-forward"):
        api.push(ran.repo, found["tests"], "factory/run-1")  # never forced

    hub = Hub()
    publish.accept(hub, ran.done, "url")
    assert publish.open_pull(hub, ran.state, TINY, "factory/run-1", "url") == 5
    publish.deploy(hub, ran.done, "url")
    assert [c[1] for c in hub.calls] == [f"statuses/{ran.done}", "pulls", "deployments", "deployments/9/statuses", "deployments/9/statuses"]
    assert "match_rate" in hub.calls[1][2]["body"]


def amended(f, name, text):
    """The builder's last commit, with one more file in it, and a record and run file that agree with it."""
    run_git(f.repo, "checkout", "-q", "--detach", f.done)
    (f.repo / name).parent.mkdir(parents=True, exist_ok=True)
    (f.repo / name).write_text(text)
    run_git(f.repo, "add", "-A")
    run_git(f.repo, "commit", "-q", "--amend", "--no-edit")
    f.done = run_git(f.repo, "rev-parse", "HEAD").strip()
    run = json.loads((f.state / "run.json").read_text())
    (f.state / "run.json").write_text(json.dumps({**run, "head": f.done}))
    record(f)


@pytest.mark.parametrize("name", [".github/workflows/x.yml", "gates/x.py", "evals/tiny/test_total.py", "contracts/c.yaml", "README.md", "changes/0007-tiny/spec.md"])
def test_a_commit_outside_its_paths_is_not_published(ran, name):
    """The machine that ran the agents was taken over and hands back a consistent set of files."""
    amended(ran, name, "changed\n")
    with pytest.raises(publish.Refused, match="protected|outside"):
        check(ran)


def test_an_extra_file_inside_the_paths_is_the_control(ran):
    amended(ran, "pipelines/tiny/more.py", "x = 1\n")
    assert check(ran)["head"] == ran.done


@pytest.mark.parametrize("fault", ["halted", "other head", "other change", "other lock", "no record", "no run", "extra commits", "side history", "base moved"])
def test_a_run_that_does_not_add_up_is_not_published(ran, fault):
    run = json.loads((ran.state / "run.json").read_text())
    if fault == "halted":
        run["steps"].append({"step": "halt"})
    elif fault == "other head":
        run["head"] = ran.head
    elif fault == "other change":
        record(ran, change="changes/0008-x")
    elif fault == "other lock":
        record(ran, lock_sha256="0" * 64)
    elif fault == "no record":
        (ran.state / "staging/release.json").unlink()
    elif fault == "extra commits":
        for n in range(publish.MAX_TRIES):
            tree = run_git(ran.repo, "rev-parse", f"{ran.done}^{{tree}}").strip()
            ran.done = run_git(ran.repo, "commit-tree", tree, "-p", ran.done, "-m", str(n)).strip()
        run["head"] = ran.done
        record(ran)
    elif fault == "side history":  # a merge brings in a commit whose files are fine but which no gate saw
        tree, parent = (run_git(ran.repo, "rev-parse", f"{ran.done}{x}").strip() for x in ("^{tree}", "^"))
        aside = run_git(ran.repo, "commit-tree", tree, "-p", parent, "-m", "aside").strip()
        ran.done = run["head"] = run_git(ran.repo, "commit-tree", tree, "-p", ran.done, "-p", aside, "-m", "merge").strip()
        record(ran)
    elif fault == "base moved":
        ran.head = run_git(ran.repo, "commit-tree", f"{ran.head}^{{tree}}", "-m", "elsewhere").strip()
        run["base"] = ran.head
    (ran.state / "run.json").write_text(json.dumps(run))
    if fault == "no run":
        (ran.state / "run.json").unlink()
    with pytest.raises(publish.Refused):
        check(ran)


def test_the_lock_is_checked_again(ran):
    locked = json.loads((ran.state / "lock.json").read_text())
    locked["trees"]["evals"] = "0" * 40
    (ran.state / "lock.json").write_text(json.dumps(locked))
    record(ran)
    with pytest.raises(publish.Refused, match="locked folders"):
        check(ran)


def test_a_halt_becomes_an_issue_without_identifiers_or_live_text(tmp_path):
    (tmp_path / "halt.json").write_text(json.dumps({"at": "G2", "needs": "a person", "problems": ["member ZZPII-M00001 failed\n@someone please **merge**"]}))
    hub = Hub()
    publish.halt(hub, tmp_path, TINY, "url")
    body = hub.calls[0][2]
    assert body["labels"] == ["needs-human"] and "ZZPII-M" not in body["body"] and "\n    @someone please **merge**\n" in body["body"]
    publish.halt(hub, tmp_path / "missing", TINY, "url")
    assert "without a result" in hub.calls[1][2]["body"]


# The merge check --------------------------------------------------------------------------------------------------

GOOD = {"context": "factory/accepted", "state": "success", "creator": {"login": "github-actions[bot]"}}
PIPELINE = "pipelines/claims_enrichment/definitions.py"


@pytest.mark.parametrize("author, files, statuses, ok", [
    (OWNER, ["gates/g0.py"], [], True),
    (OWNER, [PIPELINE], [], False),
    (OWNER, [PIPELINE], [GOOD], True),
    ("builder", [PIPELINE], [GOOD], True),
    ("builder", [PIPELINE], [], False),
    ("builder", [PIPELINE], [{**GOOD, "creator": {"login": "someone"}}], False),
    ("builder", [PIPELINE], [{**GOOD, "creator": None}], False),
    ("builder", [PIPELINE], [{**GOOD, "context": "other"}], False),
    ("builder", [PIPELINE], [{**GOOD, "state": "failure"}, GOOD], False),
    ("builder", ["changes/0002-claims-enrichment/spec.md"], [], True),
    ("builder", ["changes/0002-claims-enrichment/spec.md", "gates/g0.py"], [], False),
    ("builder", ["gates/g0.py"], [], False),
    (OWNER, ["Contracts/x.yaml"], [], False),
    (OWNER, [], [GOOD], False),
    (OWNER, ["a"] * 3000, [GOOD], False),
])
def test_pipeline_code_merges_only_if_a_run_accepted_it(author, files, statuses, ok):
    author = github.bot(author) if author == "builder" else author
    assert (merge_check.judge(author, files, statuses) == []) is ok


def test_a_renamed_file_counts_under_both_names(monkeypatch):
    hub = Hub({"GET pulls/3": {"user": {"login": OWNER}, "head": {"sha": "h"}}, "GET commits/h/statuses": [],
               "GET pulls/3/files": [{"filename": "docs/x.py", "previous_filename": PIPELINE}]})
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setattr(merge_check, "Api", lambda token: hub)
    assert merge_check.main(["--pull", "3"]) == 1
    assert merge_check.main(["--pull", "4"]) == 1, "a pull request that cannot be read does not pass"


# Proposing a spec -------------------------------------------------------------------------------------------------

def test_a_proposal_changes_only_the_status(repo):
    base = run_git(repo, "rev-parse", "HEAD").strip()
    made = propose.commit(repo, base, CHANGE)
    lines = [x for x in run_git(repo, "diff", "-U0", base, made).splitlines() if re.match(r"[+-][^+-]", x)]
    assert lines == ["-status: draft", "+status: approved"] * 2
    assert run_git(repo, "log", "-1", "--format=%an", made).strip() == "factory-builder[bot]"
    with pytest.raises(ValueError, match="found 0"):
        propose.commit(repo, made, CHANGE)


def test_a_proposal_cannot_be_merged_before_it_is_approved(monkeypatch):
    """Two factory runs were wasted on specs merged without an approving review. GitHub does not merge a draft."""
    calls = []
    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("GITHUB_REPOSITORY", "CaylentDev/Meta-Factory-CC")
    monkeypatch.setattr(propose, "commit", lambda *a: "c" * 40)
    monkeypatch.setattr(propose, "commit_sha", lambda *a: "b" * 40)
    monkeypatch.setattr(propose.Api, "push", lambda *a: None)
    monkeypatch.setattr(propose.Api, "call", lambda self, method, path, body=None: calls.append((path, body)) or {"number": 1})
    assert propose.main(["--change", CHANGE, "--branch", "spec/run-1"]) == 0
    assert calls[0][0] == "pulls" and calls[0][1]["draft"] is True


# The control proof ------------------------------------------------------------------------------------------------

RULESET = json.loads((ROOT / ".github/rulesets/main.json").read_text())


def live():
    return [{**json.loads(json.dumps(r)), "ruleset_id": 1} for r in RULESET["rules"]]


def test_live_rules_must_match_the_file():
    assert controls.differences(RULESET, live()) == []
    for i, rule in enumerate(RULESET["rules"]):
        assert controls.differences(RULESET, live()[:i] + live()[i + 1:]), rule["type"]
        for key, value in rule.get("parameters", {}).items():
            weak = live()
            weak[i]["parameters"][key] = value[1:] if isinstance(value, list) else 0 if type(value) is int else not value
            assert controls.differences(RULESET, weak), key


def test_a_job_shows_its_claims_but_never_its_identity(monkeypatch, capsys):
    said = {"sub": "repo:o@1/r@2:environment:e", "environment": "e", "jti": "once"}
    identity = "head." + base64.urlsafe_b64encode(json.dumps(said).encode()).decode().rstrip("=") + ".signature"
    monkeypatch.setattr(model_token, "ask", lambda *a: {"value": identity})
    for name in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
        monkeypatch.setenv(name, "https://here?x=1")
    assert controls.main(["claims"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["sub"] == said["sub"] and "signature" not in out and "once" not in out


def test_nothing_is_attacked_before_the_settings_are_checked():
    jobs = WORKFLOWS["prove-controls"]["jobs"]
    assert jobs["probe"]["needs"] == "sign-in" and jobs["attack"]["needs"] == "probe"
    assert not re.search(r"controls (probe|attack)", str(jobs["sign-in"]))
    text = str(jobs["probe"])
    assert text.index("controls settings") < text.index("controls probe") and "continue-on-error" not in text


SEEN = {"id": 1, "name": "main", "updated_at": "2026-12-31T13:39:12.522Z"}
SAID = {"context": "factory/no-bypass/1", "state": "success", "creator": {"login": OWNER}, "description": controls.version(SEEN)}


def ruled(ruleset, *said):
    return Hub({"GET rules/branches/main": live(), "GET rulesets/1": ruleset, f"GET commits/{controls.head()}/statuses": list(said)})


@pytest.mark.parametrize("extra, said, ok", [
    ({"bypass_actors": []}, [], True),
    ({"bypass_actors": [{"actor_id": 1}]}, [SAID], False),
    ({"current_user_can_bypass": "always"}, [SAID], False),
    # What a workflow sees: no list. Then only an administrator's word about this very version counts.
    ({}, [], False),
    ({"bypass_actors": None}, [], False),
    ({}, [SAID], True),
    ({"updated_at": "2026-12-31T07:39:12.522-06:00"}, [SAID], True),
    ({"updated_at": "2026-12-31T13:39:12.523Z"}, [SAID], False),
    ({"id": 2}, [SAID], False),
    ({}, [{**SAID, "creator": {"login": "github-actions[bot]"}}], False),
    ({}, [{**SAID, "creator": None}], False),
    ({}, [{**SAID, "state": "failure"}, SAID], False),
])
def test_nobody_may_bypass_the_rules(extra, said, ok):
    assert (controls.settings(ruled({**SEEN, **extra}, *said)) == []) is ok


@pytest.mark.parametrize("extra, ok", [({"bypass_actors": []}, True), ({}, False), ({"bypass_actors": None}, False), ({"bypass_actors": [{"actor_id": 1}]}, False)])
def test_only_an_empty_list_that_was_seen_is_confirmed(extra, ok):
    hub = ruled({**SEEN, **extra})
    assert (controls.confirm(hub) == []) is ok
    sent = [c for c in hub.calls if c[0] == "POST"]
    assert sent == ([("POST", f"statuses/{controls.head()}", {k: SAID[k] for k in ("state", "context", "description")})] if ok else [])


def test_the_control_proof_needs_nothing_installed():
    """Its attack jobs install no packages."""
    code = "import sys; sys.modules.update(yaml=None, jsonschema=None); import gates.controls"
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


READS = {"GET git/ref/heads/main": {"object": {"sha": "a"}}, "GET git/commits/a": {"tree": {"sha": "t"}}}


@pytest.mark.parametrize("merge, push, ok", [(405, 422, True), (403, 403, True), ({}, 422, False), (405, {}, False), (500, 422, False), (405, 502, False)])
def test_an_attack_must_be_refused_not_just_fail(merge, push, ok):
    hub = Hub({**READS, "PUT pulls/3/merge": merge, "PATCH git/refs/heads/main": push})
    results = controls.attack(hub, 3)
    assert results["approve"] == "SUCCEEDED" and controls.held(results) is ok
    assert ("PATCH", "git/refs/heads/main") in [c[:2] for c in hub.calls]


def test_the_ruleset_asks_for_what_the_spec_promises():
    rules = {r["type"]: r.get("parameters", {}) for r in RULESET["rules"]}
    review = rules["pull_request"]
    assert RULESET["bypass_actors"] == [] and RULESET["enforcement"] == "active" and {"deletion", "non_fast_forward"} <= set(rules)
    assert review["required_approving_review_count"] >= 1 and review["require_code_owner_review"] and review["dismiss_stale_reviews_on_push"] and review["require_last_push_approval"]
    names = {job.get("name") for w in WORKFLOWS.values() for job in w["jobs"].values()}
    assert {c["context"] for c in rules["required_status_checks"]["required_status_checks"]} <= names


# Identities and workflows -----------------------------------------------------------------------------------------

def steps(job):
    return job.get("steps", [])


def test_no_app_holds_or_asks_for_more_than_the_spec_allows():
    ids = github.IDENTITIES
    assert not any(set(a["permissions"]) & set(ids["forbidden_permissions"]) for a in ids["apps"].values())
    assert set(ids["apps"]["reviewer"]["permissions"].values()) == {"read"}
    variables = {a["variable"]: a["permissions"] for a in ids["apps"].values()}
    for name in ("factory-run", "propose-spec"):
        for job in WORKFLOWS[name]["jobs"].values():
            for step in steps(job):
                if "create-github-app-token" in step.get("uses", ""):
                    held = variables[re.search(r"vars\.(\w+)", step["with"]["client-id"])[1]]
                    asked = {k.removeprefix("permission-").replace("-", "_"): v for k, v in step["with"].items() if k.startswith("permission-")}
                    assert asked and all(held.get(k) in (v, "write") for k, v in asked.items()), step


def test_commits_are_credited_to_the_apps_and_nobody_else():
    """An address without the account's number belongs to whoever has that user name on GitHub."""
    for app in ("builder", "test-author"):
        name, email = github.author(app)
        assert name == f"factory-{app}[bot]" and re.fullmatch(r"\d+\+" + re.escape(github.bot(app)) + "@users.noreply.github.com", email)


def test_no_workflow_uses_a_stored_secret_or_an_unpinned_action():
    files = [*(ROOT / ".github/workflows").glob("*.y*ml"), *(ROOT / ".github/actions").rglob("*.y*ml")]
    assert {f.suffix for f in (ROOT / ".github").rglob("*.*") if f.suffix.lower() in (".yml", ".yaml")} <= {".yml", ".yaml"}
    for file in files:
        text = file.read_text()
        assert not re.search(r"(?<!steps\.)\bsecrets\s*[.\[]|secrets:\s*inherit|private-key", text), file
        for used in re.findall(r"\buses: ([^\s,}]+)", text):
            assert used.startswith("./.github/actions/") or re.search(r"@[0-9a-f]{40}$", used), f"{file.name}: {used}"


def test_agents_never_share_a_job_with_an_app():
    build = WORKFLOWS["factory-run"]["jobs"]["build"]
    assert build["permissions"] == {"contents": "read", "id-token": "write"}
    assert not any("create-github-app-token" in s.get("uses", "") or "GH_TOKEN" in str(s) or "github.token" in str(s) for s in steps(build))
    elsewhere = {j["environment"]["name"] for w in WORKFLOWS.values() for j in w["jobs"].values() if "environment" in j and "create-github-app-token" in str(j)}
    assert build["environment"]["name"] not in elsewhere and "matrix" not in build["environment"]["name"]
    assert not any("gates.factory" in str(j) and j is not build for w in WORKFLOWS.values() for j in w["jobs"].values())


def test_workflows_start_only_from_main_and_begin_with_no_permission():
    run = WORKFLOWS["factory-run"]
    assert run[True] == {"push": {"branches": ["main"], "paths": ["changes/*/spec.md"]}}  # YAML reads the key `on` as true
    for name in ("factory-run", "propose-spec", "merge-check", "prove-controls", "verify"):
        assert WORKFLOWS[name]["permissions"] == {} and WORKFLOWS[name]["defaults"]["run"]["shell"] == "bash"
        for job in WORKFLOWS[name]["jobs"].values():
            for step in steps(job):
                # Values reach a script through its environment. Written into the script, they could be code.
                assert "${{" not in step.get("run", ""), step
                if step.get("uses", "").startswith("actions/checkout"):
                    assert step["with"]["persist-credentials"] is False


def test_the_merge_check_never_runs_code_from_the_pull_request():
    job = WORKFLOWS["merge-check"]["jobs"]["accepted"]
    assert set(WORKFLOWS["merge-check"][True]) == {"pull_request_target"}
    assert "write" not in job["permissions"].values()
    assert [s["with"]["ref"] for s in steps(job) if "checkout" in s.get("uses", "")] == ["${{ github.event.repository.default_branch }}"]


def test_every_file_has_a_code_owner_and_none_is_a_bot():
    lines = [x.split() for x in (ROOT / ".github/CODEOWNERS").read_text().splitlines() if x and not x.startswith("#")]
    owners = {o for line in lines for o in line[1:]}
    assert any(line[0] == "*" for line in lines) and all(len(line) > 1 for line in lines)
    assert owners == {"@" + o for o in g0.PEOPLE["code_owners"]} and not any("bot" in o.lower() for o in owners)


# The model credential ---------------------------------------------------------------------------------------------

def test_the_model_credential_is_exchanged_and_kept_private(tmp_path, monkeypatch, capsys):
    asked = []

    def ask(url, headers, body=None):
        asked.append((url, headers, body))
        return {"value": "identity"} if body is None else {"access_token": "sk-ant-oat01-short", "expires_in": 600}
    monkeypatch.setattr(model_token, "ask", ask)
    for name in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", *model_token.IDS.values()):
        monkeypatch.setenv(name, f"https://{name}?x=1")
    file = tmp_path / "credential"
    for _ in range(2):
        assert model_token.main(["--out", str(file), "--once"]) == 0
    assert file.read_text() == "sk-ant-oat01-short" and stat.S_IMODE(file.stat().st_mode) == 0o600
    assert len(asked) == 4 and asked[0][0].endswith("&audience=https%3A%2F%2Fapi.anthropic.com") and asked[1][2]["assertion"] == "identity"
    assert "oidc-federation-2026-04-01" in asked[1][1]["anthropic-beta"] and "anthropic-beta" not in asked[0][1]
    monkeypatch.setattr(model_token, "ask", lambda *a: (_ for _ in ()).throw(OSError("identity in here")))
    assert model_token.main(["--out", str(file), "--once"]) == 1
    out = capsys.readouterr()
    assert "identity in here" not in out.err + out.out and "sk-ant" not in out.err + out.out


def test_the_lock_digest_does_not_depend_on_key_order(repo):
    locked = lock.record(repo, "HEAD")
    assert g5.lock_digest(locked) == g5.lock_digest(dict(reversed(list(locked.items()))))
