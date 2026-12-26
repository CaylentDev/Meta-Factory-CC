"""G0: approval by the right person, of the exact version, with policy satisfied."""
import copy

import pytest
from factory_fixture import CHANGE, Factory

from gates import g0


@pytest.fixture
def f(tmp_path):
    return Factory(tmp_path)


def problems(f, evidence=None):
    return g0.check(f.repo, "HEAD", CHANGE, f.evidence if evidence is None else evidence)[0].problems


def test_an_approved_spec_passes(f):
    assert problems(f) == []


@pytest.mark.parametrize("change", [
    lambda e: e.update(approvals=[]),
    lambda e: e["approvals"][0].update(login="someone-else"),
    lambda e: e["approvals"][0].update(login="factory-reviewer[bot]"),
    lambda e: e["approvals"][0].update(commit_sha="0" * 40),
    lambda e: e.update(author="BreakthruDevelopment"),
    lambda e: e.pop("head_sha"),
    lambda e: e.clear(),
], ids=["none", "stranger", "bot", "older-version", "own-spec", "no-head", "empty"])
def test_a_missing_or_wrong_approval_stops_the_run(f, change):
    evidence = copy.deepcopy(f.evidence)
    change(evidence)
    assert any("no code owner approved" in p for p in problems(f, evidence))


def test_a_draft_does_not_start_a_run(f):
    text = (f.repo / CHANGE / "spec.md").read_text().replace("status: approved", "status: draft")
    (f.repo / CHANGE / "spec.md").write_text(text)
    (f.repo / CHANGE / "spec.yaml").write_text(text.split("---\n")[1])
    f.commit()
    assert any("draft" in p for p in problems(f))


def test_a_spec_changed_after_approval_stops_the_run(f):
    approved = f.evidence
    f.spec(slos={"freshness_minutes": 999, "staging_run_minutes": 15, "success_rate": 0.5})
    assert any("not the one that was approved" in p for p in problems(f, approved))


def test_an_overclassified_spec_is_refused_by_policy(f):
    f.spec(data_classification="regulated", risk_tier="regulated")
    assert any("above the factory's internal" in p for p in problems(f))


def test_a_concern_needs_its_policy_owner(f):
    f.spec(concerns=[{"id": "C-01", "text": "t", "policy_area": "data"}], owners={
        "product_owner": "Michael", "policy_owners": {"data": "Someone Else"}, "release_manager": "Michael"})
    assert any("C-01 needs approval from Someone Else" in p for p in problems(f))


def test_no_answer_from_opa_is_a_refusal(f, monkeypatch):
    monkeypatch.setattr(g0.shutil, "which", lambda name: "/bin/true")
    assert any("could not be checked" in p for p in problems(f))
    monkeypatch.setattr(g0.shutil, "which", lambda name: None)
    assert any("not installed" in p for p in problems(f))
