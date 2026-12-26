"""AC-11: a reviewer cannot talk a finding down, and a malformed or empty review blocks."""
import copy

import pytest
from conftest import ROOT
from factory_fixture import CODE, Factory, doc, finding, review

from gates.review import judge, rubric
from gates.specdoc import SpecError

MINIMUMS = {"data-loss": "blocker", "out-of-plan": "major", "clarity": "nit"}


def outcome(answer):
    return judge("G4", answer, MINIMUMS, {CODE})


def test_minor_findings_pass_and_are_kept():
    verdict = outcome(review(finding("clarity", "minor"), finding("out-of-plan", "nit")))
    assert verdict.passed
    assert [(f["reported"], f["severity"]) for f in verdict.details["findings"]] == [("minor", "minor"), ("nit", "major")]


@pytest.mark.parametrize("kind,level", [("data-loss", "nit"), ("clarity", "blocker"), ("made-up", "nit")], ids=["under-rated", "raised", "unknown-type"])
def test_blockers_block(kind, level):
    assert not outcome(review(finding(kind, level))).passed


@pytest.mark.parametrize("change", [
    lambda a: a.pop("findings"), lambda a: a.pop("files_reviewed"), lambda a: a.update(approved=True), lambda a: a.update(summary=""),
    lambda a: a["findings"].append({"type": "clarity"}), lambda a: a["findings"].append(finding(severity="trivial")),
    lambda a: a.update(files_reviewed=[]), lambda a: a.update(files_reviewed=["pipelines/tiny/other.py"]),
])
def test_malformed_or_partial_reviews_block(change):
    answer = copy.deepcopy(review())
    change(answer)
    assert not outcome(answer).passed


@pytest.mark.parametrize("answer", [None, "looks good to me", [], {}])
def test_no_review_blocks(answer):
    verdict = outcome(answer)
    assert not verdict.passed and not verdict.fixable, "the builder cannot fix a broken review"


def local(tmp_path, *types):
    f = Factory(tmp_path)
    (f.repo / "REVIEW.local.md").write_text(doc({"schema_version": "1.0", "finding_types": list(types)}))
    f.commit()
    return rubric(f.repo, "HEAD")


def test_local_rules_can_add_and_raise(tmp_path):
    found = local(tmp_path, {"id": "clarity", "minimum": "major", "text": "t"}, {"id": "naming", "minimum": "minor", "text": "t"})
    assert found["clarity"] == "major" and found["naming"] == "minor" and found["data-loss"] == "blocker"


def test_local_rules_cannot_lower(tmp_path):
    with pytest.raises(SpecError, match="lowers data-loss"):
        local(tmp_path, {"id": "data-loss", "minimum": "nit", "text": "t"})


def test_the_real_rubric_loads(tmp_path):
    f = Factory(tmp_path)
    assert (f.repo / "REVIEW.md").read_text() == (ROOT / "REVIEW.md").read_text()
    assert rubric(f.repo, "HEAD")["personal-data"] == "blocker"
