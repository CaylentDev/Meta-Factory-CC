"""AC-15: production waits for the release manager, and a bad release is refused or undone. The cluster and GitHub live in memory;
evals/production does the second half on a real cluster."""
import json
import re

import pytest
import yaml
from conftest import CHANGE, ROOT, run_git
from test_github_controls import GOOD, OWNER, WORKFLOWS, Hub

from gates import github, production, publish, release
from gates.staging import StagingFailed

SPEC = yaml.safe_load((ROOT / CHANGE / "spec.yaml").read_text())
INPUTS, OUTPUTS = [i["name"] for i in SPEC["inputs"]], [o["name"] for o in SPEC["outputs"]]
FINE, POOR = {"provider_match_rate": 0.99, "row_reconciliation": 0, "pii_leaks": 0}, {"provider_match_rate": 0.99, "row_reconciliation": 80, "pii_leaks": 0}
DAYS = ["2026-01-05", "2026-01-06"]


def record(letter):
    return {"schema_version": "1.0", "change": CHANGE, "spec_id": SPEC["id"], "commit": letter * 40, "image": "localhost:5001/pipeline", "digest": "sha256:" + letter * 64,
            "support": {"lakekeeper": "sha256:" + "1" * 64, "acceptance": "sha256:" + "2" * 64}, "lock_sha256": "c" * 64, "metrics": FINE,
            "slos": {"staging_run_minutes": 1, "freshness_minutes": 1, "success_rate": 1}, "tables": {n: {"rows": 1, "digest": "d", "snapshot": "1"} for n in OUTPUTS}}


class Fake(production.Production):
    """Tables are {warehouse: {name: [value, ...]}}, one value per snapshot. An image is a function from warehouse to what it writes."""

    def __init__(self, tmp_path, **behaviour):
        super().__init__(tmp_path)
        self.days, self.behaviour, self.log, self.on, self.broken = DAYS, behaviour, [], None, set()
        self.lake = {"production": {n: ["raw"] for n in INPUTS}, "shadow": {}}

    def write(self, image, warehouse):
        for name in OUTPUTS:
            self.lake[warehouse].setdefault(name, []).append(self.behaviour[image[-1]](warehouse))
        if "touches inputs" in self.broken and warehouse == "production":
            self.lake[warehouse][INPUTS[0]].append("changed")

    def revision(self, image):
        return image[-1] * 40

    def ask(self, *command, warehouse="production", timeout=600):
        verb, args, here = command[0], command[1:], self.lake[warehouse]
        self.log.append((verb, warehouse))
        if verb in self.broken:
            raise StagingFailed(f"{verb} broke")
        if verb == "snapshots":
            return {n: str(len(v)) for n, v in here.items()}
        if verb == "tables":
            return {n: {"rows": 5, "digest": here[n][-1], "columns": ["wide"] if here[n][-1] == "wide" else ["id"], "partition_by": ["day"]} for n in args}
        if verb == "copy":
            assert warehouse == "shadow"
            here.clear()
            here.update({n: list(self.lake["production"][n]) for n in args})
        if verb == "backfill":
            self.write(self.on, warehouse)
            return {"runs": [{"partitions": [d], "status": "FAILURE" if "a day" in self.broken and d == DAYS[1] else "SUCCESS"} for d in args]}
        if verb == "restore" and "restore does nothing" not in self.broken:
            for name, snapshot in json.loads(args[0]).items():
                if snapshot is None:
                    here.pop(name, None)
                else:
                    del here[name][int(snapshot):]
        return {n: str(len(v)) for n, v in here.items()}

    def pod(self, namespace, command, timeout=300, wait=True, image="", env=None):
        assert namespace == "prod-sim" and env["LAKE_WAREHOUSE"] == "shadow", "only the shadow run starts a pod of its own"
        self.log.append(("shadow run", "shadow"))
        self.write(image, "shadow")
        if "shadow leaks" in self.broken:
            self.write(image, "production")
        return 1 if "shadow run" in self.broken else 0, "", ""

    def measure(self, slug, warehouse):
        return POOR if self.lake[warehouse][OUTPUTS[0]][-1] in ("bad",) else FINE

    def run_image(self, image):
        self.log.append(("run", image and image[-1]))
        self.on = image

    def running(self):
        return {c: "other@sha256:0" if "wrong image" in self.broken else self.on for c in ("webserver", "daemon")}


def world(tmp_path, **behaviour):
    """Production with release ``a`` live, and a copy of its state."""
    fake = Fake(tmp_path, a=lambda w: "one", **behaviour)
    assert fake.release(record("a"), SPEC)["status"] == "promoted"
    return fake, look(fake)


def look(fake):
    return json.loads(json.dumps([fake.lake["production"], fake.on, fake.live]))


def test_a_good_release_goes_live_after_its_shadow_run(tmp_path):
    fake, before = world(tmp_path, b=lambda w: "two")
    fake.log.clear()
    result = fake.release(record("b"), SPEC)
    assert result["status"] == "promoted" and result["previous"] == "sha256:" + "a" * 64
    assert fake.lake["production"][OUTPUTS[0]] == ["one", "two"] and fake.on == fake.live and fake.on[-1] == "b"
    order = [name for name, _ in fake.log]
    assert order.index("shadow run") < order.index("run") < order.index("backfill")


def test_a_release_that_fails_its_shadow_run_changes_nothing(tmp_path):
    fake, before = world(tmp_path, b=lambda w: "bad")
    result = fake.release(record("b"), SPEC)
    assert result["status"] == "refused" and "row_reconciliation is 80" in result["problems"][0]
    assert look(fake) == before and ("run", "b") not in fake.log


@pytest.mark.parametrize("fault, says", [("wide", "cannot undo"), ("shadow run", "shadow run failed"), ("shadow leaks", "changed during the shadow run"), ("copy", "copy broke")])
def test_other_reasons_to_refuse(tmp_path, fault, says):
    fake, _ = world(tmp_path, b=lambda w: "wide" if fault == "wide" else "two")
    fake.broken.add(fault)
    result = fake.release(record("b"), SPEC)
    assert result["status"] == "refused" and says in " ".join(result["problems"]) and ("run", "b") not in fake.log


def test_an_image_of_another_commit_is_refused(tmp_path):
    fake, before = world(tmp_path, b=lambda w: "two")
    result = fake.release({**record("b"), "commit": "c" * 40}, SPEC)
    assert result["status"] == "refused" and look(fake) == before


BREAKS = {"worse numbers": (lambda w: "bad" if w == "production" else "two", None), "other rows": (lambda w: w, None), "a day": (lambda w: "two", "a day"),
          "backfill": (lambda w: "two", "backfill"), "wrong image": (lambda w: "two", "wrong image")}


@pytest.mark.parametrize("name", BREAKS)
def test_a_release_that_goes_wrong_in_production_is_undone(tmp_path, name):
    behaviour, broken = BREAKS[name]
    fake, before = world(tmp_path, b=behaviour)
    fake.broken |= {broken}
    result = fake.release(record("b"), SPEC)
    assert result["status"] == "rolled back" and result["problems"]
    assert look(fake) == before and ("run", "b") in fake.log
    # The old image starts only once the tables are back.
    order = [x for x in fake.log if x[0] in ("run", "restore")]
    assert [x[0] if x[0] == "restore" else x[1] for x in order[-3:]] == [None, "restore", "a"]


def test_a_surprise_after_promotion_is_undone_too(tmp_path, monkeypatch):
    fake, before = world(tmp_path, b=lambda w: "two")
    monkeypatch.setattr(production, "judge_production", lambda *a: {}["surprise"])
    assert fake.release(record("b"), SPEC)["status"] == "rolled back" and look(fake) == before


def test_a_bad_first_release_leaves_production_empty(tmp_path):
    fake = Fake(tmp_path, a=lambda w: "bad" if w == "production" else "one")
    before = look(fake)
    assert fake.release(record("a"), SPEC)["status"] == "rolled back"
    assert look(fake) == before and set(fake.lake["production"]) == set(INPUTS) and fake.on is None


@pytest.mark.parametrize("fault", ["restore does nothing", "restore", "touches inputs"])
def test_an_undo_that_did_not_work_is_said_loudly(tmp_path, fault):
    fake, _ = world(tmp_path, b=lambda w: "bad" if w == "production" else "two")
    fake.broken.add(fault)
    result = fake.release(record("b"), SPEC)
    assert result["status"] == "ROLLBACK FAILED"
    if fault == "touches inputs":
        assert fake.lake["production"][INPUTS[0]] == ["raw", "changed"], "inputs are never rolled back"


def test_a_snapshot_that_holds_other_rows_is_noticed(tmp_path):
    """The pointer went back, but the rows did not."""
    fake, _ = world(tmp_path, b=lambda w: "two")
    live = fake.ask("tables", *OUTPUTS)
    fake.lake["production"][OUTPUTS[0]][-1] = "tampered"
    assert fake.undo(fake.ask("snapshots"), fake.live, SPEC, live) == [f"{OUTPUTS[0]} does not hold the rows it held before"]


def test_each_judgement_stands_on_its_own():
    """Several checks usually fail together. Here only one thing is wrong at a time."""
    full = {n: {"rows": 5, "digest": "d", "columns": ["id"], "partition_by": ["day"]} for n in OUTPUTS}
    shadow = {"before": {}, "after": {}, "live": {}, "tables": full, "metrics": FINE}
    assert production.judge_shadow(SPEC, shadow) == []
    assert "left no rows" in production.judge_shadow(SPEC, {**shadow, "tables": {**full, OUTPUTS[1]: {**full[OUTPUTS[1]], "rows": 0}}})[0]
    assert "left no rows" in production.judge_shadow(SPEC, {**shadow, "tables": {OUTPUTS[0]: full[OUTPUTS[0]]}})[0]
    digest = "sha256:" + "a" * 64
    live = {"days": DAYS, "shadow": full, "tables": full, "metrics": FINE, "images": {c: f"x@{digest}" for c in ("webserver", "daemon")},
            "runs": [{"partitions": DAYS, "status": "SUCCESS"}]}
    assert production.judge_production(SPEC, digest, live) == []
    for poor in (POOR, {}):
        assert production.judge_production(SPEC, digest, {**live, "metrics": poor})
    assert production.judge_production(SPEC, digest, {}) and production.judge_shadow(SPEC, {})


def test_a_record_without_a_digest_is_not_released(tmp_path):
    with pytest.raises(production.jsonschema.ValidationError):
        Fake(tmp_path).release({**record("a"), "digest": "latest"}, SPEC)


# Who may release --------------------------------------------------------------------------------------------------

ENV, POLICIES = "GET environments/production", "GET environments/production/deployment-branch-policies"


def settings(**changes):
    reviewer = {"type": "User", "reviewer": {"login": OWNER}}
    return {"can_admins_bypass": False, "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
            "protection_rules": [{"type": "branch_policy"}, {"type": "required_reviewers", "reviewers": [reviewer]}], **changes}


def reviewers(*found):
    return [{"type": "required_reviewers", "reviewers": list(found)}]


MAIN = {"branch_policies": [{"name": "main", "type": "branch"}]}


@pytest.mark.parametrize("env, policies, says", [
    (settings(), MAIN, None),
    (404, MAIN, "cannot be read"),
    (settings(protection_rules=[]), MAIN, "no required reviewer"),
    (settings(protection_rules=reviewers()), MAIN, "no required reviewer"),
    (settings(protection_rules=reviewers({"type": "User", "reviewer": {"login": OWNER}}, {"type": "User", "reviewer": {"login": "x"}})), MAIN, "x can approve"),
    (settings(protection_rules=reviewers({"type": "Team", "reviewer": {"name": OWNER}})), MAIN, "team"),
    (settings(can_admins_bypass=True), MAIN, "bypass"),
    ({k: v for k, v in settings().items() if k != "can_admins_bypass"}, MAIN, "bypass"),
    (settings(deployment_branch_policy=None), MAIN, "other than main"),
    (settings(), {"branch_policies": [{"name": "main"}, {"name": "x"}]}, "other than main"),
    (settings(), {"branch_policies": [{"name": "main", "type": "tag"}]}, "other than main"),
    (settings(), 404, "cannot be read"),
])
def test_production_must_really_wait(env, policies, says):
    problems = release.gate(Hub({ENV: env, POLICIES: policies}))
    assert (problems == []) if says is None else any(says in p for p in problems)


@pytest.mark.parametrize("tier, prevented, ok", [("standard", False, True), ("elevated", True, True), ("elevated", False, False), ("regulated", None, False)])
def test_above_standard_nobody_approves_their_own_release(monkeypatch, tier, prevented, ok):
    rules = reviewers({"type": "User", "reviewer": {"login": OWNER}})
    if prevented is not None:
        rules[0]["prevent_self_review"] = prevented
    real = release.load_manifest
    monkeypatch.setattr(release, "load_manifest", lambda path: {**real(path), "risk_tier": tier})
    problems = release.gate(Hub({ENV: settings(protection_rules=rules), POLICIES: MAIN}))
    assert problems == [] if ok else any("own release" in p for p in problems)


def said(who=OWNER, state="approved", env="production"):
    return {"user": {"login": who}, "state": state, "environments": [{"name": env}]}


@pytest.mark.parametrize("reviews, ok", [([said()], True), ([said(env="Production")], True), ([], False), ([said("x")], False), ([said(github.bot("builder"))], False),
                                         ([said(state="rejected")], False), ([said(env="staging")], False), ([{**said(), "user": None}], False)])
def test_only_a_release_managers_approval_of_this_run_counts(reviews, ok):
    hub = Hub({"GET actions/runs/7/approvals": reviews})
    if ok:
        assert release.approved(hub, 7) == OWNER
    else:
        with pytest.raises(release.NoRelease):
            release.approved(hub, 7)


# What may be released ---------------------------------------------------------------------------------------------

REPO = "CaylentDev/Meta-Factory-CC"
RUN = {"id": 77, "path": release.RUN_WORKFLOW, "event": "push", "head_branch": "main", "head_sha": "b", "repository": {"full_name": REPO}}
LINK = f"https://github.com/{REPO}/actions/runs/77"


def merged(repo, extra=None):
    """A branch with a pipeline, merged into main. Returns (branch commit, merge commit)."""
    run_git(repo, "checkout", "-qb", "work")
    (repo / "infra").mkdir()
    (repo / "infra/x").write_text("x")
    (repo / "fixtures").mkdir()
    (repo / "fixtures/x").write_text("x")
    (repo / "evals/claims_enrichment").mkdir()
    (repo / "evals/claims_enrichment/x").write_text("x")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "work")
    head = run_git(repo, "rev-parse", "HEAD").strip()
    run_git(repo, "checkout", "-q", "main")
    (repo / (extra or "docs/other.md")).parent.mkdir(exist_ok=True)
    (repo / (extra or "docs/other.md")).write_text("someone else's change")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "meanwhile")
    run_git(repo, "merge", "-q", "--no-ff", "-m", "merge", "work")
    return head, run_git(repo, "rev-parse", "HEAD").strip()


@pytest.mark.parametrize("status, run, ok", [
    ({}, {}, True), ({"state": "failure"}, {}, False), ({"creator": {"login": "x"}}, {}, False), ({"context": "x"}, {}, False),
    ({"target_url": LINK.replace("CaylentDev", "Other")}, {}, False), ({"target_url": LINK + "/../78"}, {}, False), ({"target_url": None}, {}, False),
    ({}, {"path": ".github/workflows/other.yml"}, False), ({}, {"event": "pull_request"}, False), ({}, {"head_branch": "x"}, False),
    ({}, {"repository": {"full_name": "Other/x"}}, False)])
def test_a_merge_is_traced_to_the_run_that_accepted_it(repo, status, run, ok):
    head, sha = merged(repo)
    hub = Hub({f"GET commits/{head}/statuses": [{**GOOD, "target_url": LINK, **status}], "GET actions/runs/77": {**RUN, **run}})
    if ok:
        assert release.find(repo, hub, sha) == {"commit": head, "run": 77, "base": "b"}
    else:
        with pytest.raises(release.NoRelease):
            release.find(repo, hub, sha)


def test_a_commit_that_is_not_a_merge_is_not_released(repo):
    with pytest.raises(release.NoRelease, match="not a merge"):
        release.find(repo, Hub(), run_git(repo, "rev-parse", "HEAD").strip())


@pytest.mark.parametrize("extra, ok", [(None, True), ("infra/y", False), ("contracts/y.yaml", False), ("pipelines/claims_enrichment/y.py", False)])
def test_main_must_still_hold_what_staging_accepted(repo, tmp_path, monkeypatch, extra, ok):
    head, sha = merged(repo, extra)
    (tmp_path / "s/staging").mkdir(parents=True)
    (tmp_path / "s/staging/release.json").write_text(json.dumps(record("a")))
    asked = []
    monkeypatch.setattr(publish, "verify", lambda *a: asked.append(a) or {"head": head})
    found = {"commit": head, "run": 77, "base": "b"}
    if ok:
        assert release.check(repo, tmp_path / "s", sha, found) == record("a") and asked == [(repo, tmp_path / "s", CHANGE, "b")]
        with pytest.raises(release.NoRelease, match="another commit"):
            release.check(repo, tmp_path / "s", sha, {**found, "commit": "e" * 40})
    else:
        with pytest.raises(release.NoRelease, match="not what staging accepted"):
            release.check(repo, tmp_path / "s", sha, found)


def test_a_failed_release_becomes_an_issue(tmp_path):
    hub = Hub()
    release.report(hub, tmp_path, "url")
    (tmp_path / "production.json").write_text(json.dumps({"status": "rolled back", "change": CHANGE, "problems": ["ZZPII-M00001 @someone"]}))
    release.report(hub, tmp_path, "url")
    first, second = (c[2] for c in hub.calls)
    assert "without a result" in first["body"] and "rolled back" in second["title"] and "ZZPII-M" not in second["body"] and second["labels"] == ["needs-human"]


def test_the_production_workflow_checks_before_and_after_the_approval():
    flow = WORKFLOWS["production"]
    assert flow[True] == {"push": {"branches": ["main"], "paths": ["pipelines/**"]}} and flow["permissions"] == {} and flow["concurrency"]["cancel-in-progress"] is False
    candidate, job = flow["jobs"]["candidate"], flow["jobs"]["release"]
    assert "environment" not in candidate and "write" not in candidate["permissions"].values()
    assert job["needs"] == "candidate" and job["environment"] == {"name": "production"} and "if" not in job
    runs = [s.get("run", "") for s in candidate["steps"]]
    assert [re.search(r"gates\.release (\w+)", r)[1] for r in runs if "gates.release" in r] == ["gate", "find", "check"]
    after = [m for s in job["steps"] for m in re.findall(r"gates\.(?:release )?(\w+)", s.get("run", ""))]
    assert after == ["approved", "check", "production", "report"]
    assert not any("continue-on-error" in s for j in (candidate, job) for s in j["steps"])
    for step in candidate["steps"] + job["steps"]:
        assert "${{" not in step.get("run", "") and step.get("with", {}).get("persist-credentials", False) is False
    names = [n for n, w in WORKFLOWS.items() if any((j.get("environment") or {}).get("name") == "production" for j in w["jobs"].values())]
    assert names == ["production"]
