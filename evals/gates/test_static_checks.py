"""The rule half of G4."""
import pytest
from factory_fixture import Factory

from gates.static_checks import check, unpinned

D = "sha256:" + "a" * 64


@pytest.mark.parametrize("text,bad", [
    (f"FROM python:3.12@{D}\n", []), ("FROM python:3.12\n", ["python:3.12"]), (f"FROM a@{D} AS build\nFROM build\nFROM scratch\n", []),
    (f"FROM --platform=linux/amd64 a@{D} AS b\nfrom ubuntu as c\n", ["ubuntu"]), ("ARG B=x\nFROM $B\n", ["$B"]), (f"FROM \\\n  python:3\n", ["python:3"]),
    ("FROM a@sha256:abc\n", ["a@sha256:abc"]),
])
def test_base_images_must_be_pinned(text, bad):
    assert unpinned(text) == bad


@pytest.mark.parametrize("name,text,why", [
    ("pipelines/tiny/a.py", 'password = "hunter2hunter2"\n', "credential"),
    ("pipelines/tiny/a.py", "k = 'AKIAABCDEFGHIJKLMNOP'\n", "credential"),
    ("pipelines/tiny/a.sql", "-- 942-55-1234\n", "identifier"),
    ("pipelines/tiny/a.py", "import os\nif 'PYTEST_CURRENT_TEST' in os.environ: pass\n", "refers to the tests"),
    ("pipelines/tiny/a.py", "from evals.tiny import x\n", "refers to the tests"),
    ("pipelines/tiny/Dockerfile", "FROM python:3\n", "not pinned"),
    ("pipelines/tiny/a.bin", "a\0b", "binary"),
    ("pipelines/tiny/a.py", "x = 1\n", None),
    ("pipelines/tiny/a.py", 'password = os.environ["DB_PASSWORD"]\n', None),
    ("tests/unit/test_a.py", "import pytest\n", None),
])
def test_rules(tmp_path, name, text, why):
    f = Factory(tmp_path)
    base = f.head
    (f.repo / name).parent.mkdir(parents=True, exist_ok=True)
    (f.repo / name).write_text(text)
    f.commit()
    found = check(f.repo, base, "HEAD")
    assert (found == []) if why is None else (len(found) == 1 and why in found[0]), found
