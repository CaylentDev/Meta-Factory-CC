"""AC-09: an agent may review a standard plan. Anything above needs a person."""
import pytest
from factory_fixture import CHANGE, finding, review, tiny_spec

from gates import g1

RUBRIC = {"missing-answer": "blocker", "clarity": "nit"}
GOOD = review(files=[f"{CHANGE}/plan.md"])


def test_a_clean_agent_review_passes_a_standard_plan():
    assert g1.reviewed(tiny_spec(), CHANGE, GOOD, RUBRIC).passed


@pytest.mark.parametrize("tier", ["elevated", "regulated", "unheard-of"])
def test_higher_tiers_stop_for_a_person_whatever_the_agent_says(tier):
    spec = {**tiny_spec(), "risk_tier": tier}
    verdict = g1.reviewed(spec, CHANGE, GOOD, RUBRIC)
    assert not verdict.passed and not verdict.fixable and "a person must review" in verdict.problems[0]


@pytest.mark.parametrize("answer", [None, {}, review(files=[]), review(finding("missing-answer", "nit"), files=[f"{CHANGE}/plan.md"])],
                         ids=["none", "empty", "plan-not-read", "no-backfill-answer"])
def test_a_missing_or_bad_review_does_not_pass(answer):
    verdict = g1.reviewed(tiny_spec(), CHANGE, answer, RUBRIC)
    assert not verdict.passed and verdict.fixable == bool(answer and answer["findings"]), "only a finding is something the Builder can fix"
