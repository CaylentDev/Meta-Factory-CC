import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
CHANGE = "changes/0002-claims-enrichment"


def run_git(repo, *args, **kw):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, **kw).stdout


@pytest.fixture
def repo(tmp_path):
    """A small repository shaped like the factory, with the real sample spec as a draft, whatever became of it since."""
    r = tmp_path / "repo"
    for f in ("evals/test_a.py", "contracts/c.yaml", "policy/p.rego", ".github/workflows/w.yml", "REVIEW.md",
              "pipelines/claims_enrichment/model.sql", "tests/unit/test_u.py", "docs/readme.md"):
        (r / f).parent.mkdir(parents=True, exist_ok=True)
        (r / f).write_text(f"original {f}\n")
    (r / CHANGE).mkdir(parents=True)
    for name in ("spec.md", "spec.yaml"):
        (r / CHANGE / name).write_text((ROOT / CHANGE / name).read_text().replace("status: approved", "status: draft", 1))
    run_git(tmp_path, "init", "-q", "-b", "main", str(r))
    run_git(r, "config", "user.name", "t")
    run_git(r, "config", "user.email", "t@example.invalid")
    run_git(r, "add", "-A")
    run_git(r, "commit", "-qm", "base")
    return r
