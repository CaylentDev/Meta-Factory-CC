"""One path matcher for every gate, so no two gates disagree about what is protected.

A pattern is an exact path, or a directory followed by ``/**``. Matching folds case and Unicode form, because
``EVALS/x`` and ``evals/x`` are the same file on some machines.
"""
import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_FILE = ROOT / "policy" / "data" / "protected_paths.json"


def baseline() -> list[str]:
    """Paths the factory protects in every run, whatever the spec says."""
    return json.loads(BASELINE_FILE.read_text())["protected_paths"]


def fold(path: str) -> str:
    return unicodedata.normalize("NFKC", path).casefold()


def problem(path: str) -> str | None:
    """Why a repository path is unsafe to reason about, or None."""
    if not path or path.startswith("/") or "\\" in path:
        return "not a relative POSIX path"
    if any(unicodedata.category(c).startswith("C") for c in path):
        return "contains control or invisible characters"
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "contains an empty, '.' or '..' segment"
    if any(fold(p) == ".git" for p in parts):
        return "touches .git"
    return None


def matches(path: str, pattern: str) -> bool:
    p, pat = fold(path), fold(pattern)
    if pat.endswith("/**"):
        return p == pat[:-3] or p.startswith(pat[:-2])
    return p == pat


def match_any(path: str, patterns) -> str | None:
    return next((pat for pat in patterns if matches(path, pat)), None)


def overlap(a: str, b: str) -> bool:
    """True when some path could match both patterns."""
    base = lambda pat: pat[:-3] if pat.endswith("/**") else pat
    return matches(base(a), b) or matches(base(b), a)


def within(path: str, allowed: str) -> bool:
    """Whether everything ``path`` names is inside ``allowed``. Exact case, so it grants less than protection catches."""
    if allowed.endswith("/**"):
        return path.startswith(allowed[:-2]) or path == allowed
    return path == allowed


# Folders under evals/ that belong to the factory. A pipeline with one of these names would own its tests.
RESERVED = ("gates", "github", "maintain", "pipeline", "production", "reference", "staging")


def slug(change: str) -> str:
    """The pipeline name for a change folder: changes/0002-claims-enrichment -> claims_enrichment."""
    found = re.fullmatch(r"changes/\d{4}-([a-z0-9]+(?:-[a-z0-9]+)*)/?", change)
    if not found or found[1] in RESERVED:
        raise ValueError(f"{change!r} is not a change folder for a pipeline")
    return found[1].replace("-", "_")
