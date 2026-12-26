"""AC-08: G1 refuses a plan that leaves scope, skips a criterion or points at a test that is not there."""
import copy

import pytest
from factory_fixture import CHANGE, MEASURE, PLAN, TESTS, Factory, doc, tiny_spec

from gates import g1


@pytest.fixture
def check(tmp_path):
    f = Factory(tmp_path)
    (f.repo / "evals/tiny").mkdir()
    (f.repo / "evals/tiny/test_total.py").write_text(TESTS)
    (f.repo / "evals/tiny/measure.py").write_text(MEASURE)

    def run(change=lambda p: None, text=None):
        plan = copy.deepcopy(PLAN)
        change(plan)
        (f.repo / CHANGE / "plan.md").write_text(text if text is not None else doc(plan))
        f.commit()
        return g1.scope(f.repo, "HEAD", CHANGE, tiny_spec()).problems
    return run


def test_a_complete_plan_passes(check):
    assert check() == []


@pytest.mark.parametrize("change,why", [
    (lambda p: p["criteria"].pop("AC-02"), "AC-02 is not mapped"),
    (lambda p: p["criteria"].update({"AC-09": ["evals/tiny/test_total.py::test_ac01_adds_the_rows"]}), "AC-09 is not in the spec"),
    (lambda p: p["criteria"].update({"AC-02": ["evals/tiny/test_total.py::test_ac02_gone"]}), "does not exist"),
    (lambda p: p["criteria"].update({"AC-02": ["evals/tiny/test_total.py::test_ac01_adds_the_rows"]}), "tests something else"),
    (lambda p: p["paths"].append("evals/tiny/**"), "protected"),
    (lambda p: p["paths"].append(".github/workflows/x.yml"), "protected"),
    (lambda p: p["paths"].append("Evals/tiny/x.py"), "protected"),
    (lambda p: p["paths"].append("pipelines/**"), "outside"),
    (lambda p: p["paths"].append("pipelines/tiny/../other/x"), "segment"),
    (lambda p: p["paths"].append("README.md"), "outside"),
    (lambda p: p["design"].pop("backfill"), "backfill"),
    (lambda p: p["design"].update(late_data="n/a"), "late_data"),
    (lambda p: p.update(spec_id="0001-golden-batch-elt"), "not 0007-tiny"),
    (lambda p: p.update(extra=1), "extra"),
])
def test_an_incomplete_or_overreaching_plan_is_refused(check, change, why):
    assert any(why in p for p in check(change)), check(change)


@pytest.mark.parametrize("text", ["", "no block", "---\n[]\n---\n", "---\na: 1\na: 2\n---\n"])
def test_an_unreadable_plan_is_refused(check, text):
    assert check(text=text)
