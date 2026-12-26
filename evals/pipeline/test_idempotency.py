"""AC-10: the locked tests accept a pipeline that handles reruns, backfill and late data, and refuse ones that do not."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "evals/reference")]
import build_repo  # noqa: E402

from gates import testrun  # noqa: E402

MART = "pipelines/claims_enrichment/dbt/models/claims_enriched.sql"
WRONG = {
    "appends instead of merging": (("incremental_strategy='merge', unique_key='claim_id'", "incremental_strategy='append'"), "test_ac07"),
    "keeps the first version": (("order by submitted_date desc, billed_amount desc", "order by submitted_date"), "test_ac08"),
    "picks the latest within the wrong set": (("where reason is null\n", "where reason is null and submitted_date <= date '2026-01-31'\n"), "test_ac08"),
}


@pytest.fixture
def repo(tmp_path):
    for d in [tmp_path, *tmp_path.parents]:
        if d.stat().st_uid == 0 and not d.stat().st_mode & 0o001:
            os.chmod(d, d.stat().st_mode | 0o011)
    build_repo.approved_repo(tmp_path / "repo")
    build_repo.write(tmp_path / "repo", build_repo.files("evals", "contracts", "pipeline"))
    return tmp_path / "repo"


def outcomes(repo):
    return testrun.run_tests(repo, build_repo.commit(repo), build_repo.CHANGE)


def test_the_reference_pipeline_passes(repo):
    found = outcomes(repo)
    assert {name.split("::test_")[1][:4] for name in found} == {f"ac0{n}" for n in range(1, 9)}
    assert {r["outcome"] for r in found.values()} == {"passed"}, found


@pytest.mark.parametrize("name", WRONG)
def test_a_pipeline_that_mishandles_history_is_refused(repo, name):
    (old, new), expected = WRONG[name]
    text = (repo / MART).read_text()
    assert old in text
    (repo / MART).write_text(text.replace(old, new))
    found = outcomes(repo)
    assert any(expected in test and r["outcome"] == "failed" for test, r in found.items()), found
