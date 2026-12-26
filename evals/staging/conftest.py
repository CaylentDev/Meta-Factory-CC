"""One whole factory run with recorded agents, from approved spec to an accepted staging deployment that is left running."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "evals/reference")]
import recorded  # noqa: E402

from gates import staging  # noqa: E402


@pytest.fixture(scope="session")
def done(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("factory")
    cluster = staging.Staging(tmp / "state", keep=True)
    try:
        yield recorded.run(tmp, cluster)
    finally:
        cluster.down()
