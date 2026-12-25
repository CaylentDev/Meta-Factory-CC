"""AC-02, end to end: the real OPA binary over the real manifest and spec files."""
import copy
import json
import shutil
import subprocess

import pytest
from conftest import CHANGE, ROOT

from gates import specdoc

OPA = shutil.which("opa")
pytestmark = pytest.mark.skipif(OPA is None, reason="opa is not installed")


def evaluate(manifest, spec):
    run = subprocess.run([OPA, "eval", "--format=json", "--data", str(ROOT / "policy"), "--stdin-input", "data.factory.classification"],
                         input=json.dumps({"manifest": manifest, "spec": spec}), capture_output=True, text=True, check=True)
    return json.loads(run.stdout)["result"][0]["expressions"][0]["value"]


@pytest.fixture
def docs():
    return specdoc.load_manifest(ROOT / "factory-manifest.yaml"), copy.deepcopy(specdoc.load_spec(ROOT / CHANGE))


def test_rego_unit_tests_pass():
    subprocess.run([OPA, "test", str(ROOT / "policy")], check=True, capture_output=True)


def test_sample_spec_is_allowed(docs):
    assert evaluate(*docs)["allow"] is True


@pytest.mark.parametrize("side", ["inputs", "outputs"])
@pytest.mark.parametrize("label", ["confidential", "regulated"])
def test_overclassified_dataset_is_refused(docs, side, label):
    manifest, spec = docs
    spec[side][0]["classification"] = label
    result = evaluate(manifest, spec)
    assert result["allow"] is False
    assert any(f"is {label}, above the factory's internal" in m for m in result["deny"])
