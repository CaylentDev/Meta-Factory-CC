"""AC-01: the sample spec is accepted and every malformed variant is refused, for the right reason."""
import shutil

import pytest
from conftest import CHANGE, ROOT

from gates import specdoc, validate_spec


def write(folder, block, copy=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "spec.md").write_text(f"---\n{block}---\n\nbody\n")
    (folder / "spec.yaml").write_text(block if copy is None else copy)
    return folder


@pytest.fixture
def block():
    return (ROOT / CHANGE / "spec.yaml").read_text()


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "0002-claims-enrichment"


@pytest.mark.parametrize("change", sorted(p.name for p in (ROOT / "changes").iterdir()))
def test_committed_specs_are_valid(change):
    assert specdoc.load_spec(ROOT / "changes" / change)["id"] == change


def test_committed_manifest_is_valid():
    assert specdoc.load_manifest(ROOT / "factory-manifest.yaml")["profile"] == "batch-elt"


def test_rewritten_copy_of_the_sample_is_valid(folder, block):
    assert specdoc.load_spec(write(folder, block))


BAD = {
    "missing field": (("risk_tier: standard\n", ""), "risk_tier"),
    "unknown key": (("profile: batch-elt\n", "profile: batch-elt\nbypass: true\n"), "bypass"),
    "duplicate key": (("risk_tier: standard\n", "risk_tier: standard\nrisk_tier: standard\n"), "duplicate key"),
    "unknown class": (("data_classification: internal", "data_classification: secret"), "secret"),
    "wrong type": (("fix_attempts: 3", "fix_attempts: many"), "fix_attempts"),
    "too many fix attempts": (("fix_attempts: 3", "fix_attempts: 9"), "fix_attempts"),
    "budget above cap": (("model_budget_usd: 25", "model_budget_usd: 26"), "model_budget_usd"),
    "allowed path is protected": (("  - tests/unit/**\n", "  - evals/**\n"), "overlaps protected path"),
    "allowed path inside protected": (("  - tests/unit/**\n", "  - .github/workflows/x.yml\n"), "overlaps protected path"),
    "allowed path in other case": (("  - tests/unit/**\n", "  - Evals/x/**\n"), "overlaps protected path"),
    "allowed parent of protected": (("  - tests/unit/**\n", "  - pipelines/../evals/**\n"), "'..' segment"),
    "catch-all allowed path": (("  - tests/unit/**\n", "  - '**'\n"), "does not match"),
    "repeated criterion": (("{id: AC-02,", "{id: AC-01,"), "appears more than once"),
    "wrong id": (('id: "0002-claims-enrichment"', 'id: "0003-other"'), "does not match folder"),
    "contract outside contracts": (("contracts/raw_claims.yaml", "docs/raw_claims.yaml"), "does not match"),
    "invalid yaml": (("owners:\n", "owners: [\n"), "invalid YAML"),
}


@pytest.mark.parametrize("name", BAD)
def test_malformed_spec_is_refused(name, folder, block):
    (old, new), reason = BAD[name]
    assert block.count(old) >= 1, "fixture no longer matches the sample spec"
    with pytest.raises(specdoc.SpecError) as err:
        specdoc.load_spec(write(folder, block.replace(old, new, 1)))
    assert reason in str(err.value)


def test_drifted_copy_is_refused(folder, block):
    with pytest.raises(specdoc.SpecError, match="differs"):
        specdoc.load_spec(write(folder, block, copy=block.replace("internal", "public")))


def test_spec_cannot_drop_a_baseline_protection(folder, block):
    weaker = block.replace("  - evals/**\n", "").replace("  - tests/unit/**\n", "  - evals/**\n")
    with pytest.raises(specdoc.SpecError, match="overlaps protected path"):
        specdoc.load_spec(write(folder, weaker))


def test_missing_frontmatter_is_refused(folder):
    folder.mkdir()
    (folder / "spec.md").write_text("# no block\n")
    with pytest.raises(specdoc.SpecError, match="frontmatter"):
        specdoc.load_spec(folder)


def test_cli_exit_codes(tmp_path, monkeypatch):
    shutil.copytree(ROOT / CHANGE, tmp_path / CHANGE)
    shutil.copy(ROOT / "factory-manifest.yaml", tmp_path)
    monkeypatch.chdir(tmp_path)
    assert validate_spec.main([CHANGE]) == 0
    assert validate_spec.main([]) == 1
    (tmp_path / CHANGE / "spec.yaml").unlink()
    assert validate_spec.main([CHANGE]) == 1
