"""G0: approval by the right person, of the exact version, with policy satisfied."""
import copy

import pytest
import yaml
from conftest import ROOT
from factory_fixture import CHANGE, Factory, tiny_spec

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
    assert any("C-01, on data policy, needs approval from Someone Else" in p for p in problems(f))


@pytest.fixture
def two_people(monkeypatch):
    """Dana owns data policy and is known to GitHub as dana."""
    monkeypatch.setattr(g0, "PEOPLE", {**g0.PEOPLE, "people": {"Michael": "BreakthruDevelopment", "Dana": "dana"},
                                       "policy_owners": {**g0.PEOPLE["policy_owners"], "data": ["Michael", "Dana"]}})


def owners(**changes):
    return {"product_owner": "Michael", "policy_owners": {"data": "Dana"}, "release_manager": "Michael", **changes}


def and_dana(f):
    return {**f.evidence, "approvals": [*f.evidence["approvals"], {"login": "dana", "commit_sha": f.head}]}


@pytest.mark.parametrize("changes, says", [
    ({"product_owner": "Ghost"}, "Ghost is not a product owner"), ({"release_manager": "Ghost"}, "Ghost is not a release manager"),
    ({"policy_owners": {"data": "Ghost"}}, "Ghost does not own data policy"), ({"policy_owners": {"security": "Dana"}}, "Dana does not own security policy"),
    ({"policy_owners": {"made up": "Michael"}}, "Michael does not own made up policy")])
def test_a_spec_cannot_appoint_its_own_owners(f, two_people, changes, says):
    f.spec(owners=owners(**changes))
    assert any(says in p for p in problems(f, and_dana(f)))


def test_the_product_owner_must_approve(f, monkeypatch):
    monkeypatch.setattr(g0, "PEOPLE", {**g0.PEOPLE, "people": {**g0.PEOPLE["people"], "Pat": "pat"}, "product_owners": ["Pat"]})
    f.spec(owners=owners(product_owner="Pat", policy_owners={"data": "Michael"}))
    assert problems(f) == ["the spec needs approval from Pat"]


def lowered(f, by):
    """The second output leaves the class of its inputs."""
    outputs = tiny_spec()["outputs"]
    outputs[1]["classification"] = "public"
    f.spec(owners=owners(), outputs=outputs, declassifications=[{"output": outputs[1]["name"], "approved_by": by, "reason": "only counts"}])


def test_a_declassification_its_owner_approved_passes(f, two_people):
    lowered(f, "Dana")
    assert problems(f, and_dana(f)) == []


def test_a_declassification_needs_its_owners_own_approval(f, two_people):
    lowered(f, "Dana")
    assert [p for p in problems(f) if "declassifying" in p and "needs approval from Dana" in p]
    lowered(f, "Ghost")
    assert any("without an approved declassification" in p for p in problems(f, and_dana(f)))
    f.spec(**{**yaml.safe_load((f.repo / CHANGE / "spec.yaml").read_text()), "owners": owners(policy_owners={"data": "Ghost"})})
    assert any("Ghost does not own data policy" in p for p in problems(f, and_dana(f))) and any("needs approval from Ghost" in p for p in problems(f, and_dana(f)))


def masked(f, by):
    """A regulated factory with an exception, and a spec that uses it."""
    manifest = yaml.safe_load((ROOT / "factory-manifest.yaml").read_text())
    manifest.update(data_classification="regulated", risk_tier="regulated", staging_data="masked", model_endpoint={"name": "x", "zdr": True},
                    exceptions={"masked_staging": {"approved_by": by, "reason": "none"}})
    (f.repo / "factory-manifest.yaml").write_text(yaml.safe_dump(manifest))
    f.spec(data_classification="regulated", risk_tier="regulated", staging_data="masked", owners=owners(policy_owners={"data": by}))


def test_the_masked_data_exception_needs_its_owners_own_approval(f, two_people):
    masked(f, "Dana")
    assert problems(f, and_dana(f)) == []
    assert problems(f) == ["the exception for masked staging data needs approval from Dana"]
    masked(f, "Ghost")
    assert "Ghost does not own data policy" in problems(f, and_dana(f))


@pytest.fixture
def cost_is_another(monkeypatch, two_people):
    """Carl owns cost policy only."""
    monkeypatch.setattr(g0, "PEOPLE", {**g0.PEOPLE, "people": {**g0.PEOPLE["people"], "Carl": "carl"}, "policy_owners": {**g0.PEOPLE["policy_owners"], "cost": ["Carl"]}})


@pytest.mark.parametrize("how", [lowered, masked], ids=["declassification", "masked data"])
@pytest.mark.parametrize("named", [{"data": "Dana", "cost": "Carl"}, {"cost": "Carl"}, {"data": "Carl"}], ids=["beside the data owner", "no data owner", "as data owner"])
def test_an_owner_of_another_policy_cannot_answer_for_data(f, cost_is_another, how, named):
    how(f, "Carl")
    f.spec(**{**yaml.safe_load((f.repo / CHANGE / "spec.yaml").read_text()), "owners": owners(policy_owners=named)})
    everyone = {**and_dana(f), "approvals": [*and_dana(f)["approvals"], {"login": "carl", "commit_sha": f.head}]}
    says = "Carl does not own data policy" if named == {"data": "Carl"} else "without an approved declassification" if how is lowered else "unless the owner of data policy"
    assert any(says in p for p in problems(f, everyone)), problems(f, everyone)


def test_an_empty_exception_is_refused_plainly(f):
    with (f.repo / "factory-manifest.yaml").open("a") as fh:
        fh.write("exceptions: null\n")
    f.commit()
    assert problems(f) == ["exceptions: None is not of type 'object'"]


def test_case_does_not_matter_in_a_login(f):
    f.evidence["approvals"][0]["login"] = "breakthrudevelopment"
    assert problems(f) == []
    f.evidence["author"] = "BREAKTHRUDEVELOPMENT"
    assert any("no code owner approved" in p for p in problems(f))


def test_the_manifest_is_the_one_on_main_not_the_one_on_disk(f):
    text = (f.repo / "factory-manifest.yaml").read_text()
    (f.repo / "factory-manifest.yaml").write_text(text.replace("data_classification: internal", "data_classification: public"))
    assert problems(f) == []
    f.commit()
    assert any("above the factory's public" in p for p in problems(f))
    (f.repo / "factory-manifest.yaml").write_text(text)
    assert any("above the factory's public" in p for p in problems(f))


def test_no_answer_from_opa_is_a_refusal(f, monkeypatch):
    monkeypatch.setattr(g0.shutil, "which", lambda name: "/bin/true")
    assert any("could not be checked" in p for p in problems(f))
    monkeypatch.setattr(g0.shutil, "which", lambda name: None)
    assert any("not installed" in p for p in problems(f))
