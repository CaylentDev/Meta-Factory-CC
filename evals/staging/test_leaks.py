"""Identifiers and this cluster's own secrets stay out of every log, and the search for them works."""
import pytest

from gates import g5


def test_nothing_leaked(done):
    print(done["seen"]["leaks"])
    assert len(done["seen"]["leaks"]) >= 9 and not g5.leaks(done["seen"])


@pytest.mark.parametrize("kind", ["identifier", "secret"])
def test_a_planted_leak_is_found(done, kind):
    cluster = done["cluster"]
    text = "ZZPII-M00001" if kind == "identifier" else cluster.secrets["hash_key"]
    cluster.k("-n", "staging", "exec", "-i", "deploy/dagster", "-c", "daemon", "--", "sh", "-c", "cat > /tmp/dagster/planted.txt", stdin=f"a line with {text}\n")
    found = cluster.leaks(done["seen"])
    cluster.k("-n", "staging", "exec", "deploy/dagster", "-c", "daemon", "--", "rm", "/tmp/dagster/planted.txt")
    assert g5.leaks({"leaks": found}) == ["1 lines in run logs in daemon hold an identifier or a secret"]
