"""Find and remove personal identifiers from text. Used by the model gateway and as a filter on job logs.

    some-command 2>&1 | python -m gates.redact

It knows the shapes the synthetic data uses: member IDs, member names, social security numbers, and a birth date that
is labelled or that follows a social security number. It cannot recognize a bare date or an identifier that has been
encoded, so it backs up the rule that such values are never printed; it does not replace it.
"""
import re
import sys

_DATE = r"\d{4}-\d{2}-\d{2}"
_SSN = r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])"
PATTERNS = [
    ("date_of_birth", re.compile(rf"({_SSN}[\"']?\s*[,|\t;]\s*[\"']?){_DATE}"), r"\1[REDACTED:date_of_birth]"),
    ("date_of_birth", re.compile(rf"(?i)((?:date_of_birth|birth_?date|dob)\W{{1,6}}){_DATE}"), r"\1[REDACTED:date_of_birth]"),
    ("ssn", re.compile(_SSN), "[REDACTED:ssn]"),
    ("member_id", re.compile(r"ZZPII-M\d+"), "[REDACTED:member_id]"),
    ("member_name", re.compile(r"ZZPII[ _]Person\d+"), "[REDACTED:member_name]"),
]


def redact(text: str) -> tuple[str, int]:
    """The text without identifiers, and how many were removed."""
    total = 0
    for _, pattern, replacement in PATTERNS:
        text, n = pattern.subn(replacement, text)
        total += n
    return text, total


def kinds(text: str) -> set[str]:
    """Which kinds of identifier the text holds."""
    return {kind for kind, pattern, _ in PATTERNS if pattern.search(text)}


def kinds_json(value) -> set[str]:
    """The same for every string in a decoded JSON value, object keys included."""
    if isinstance(value, str):
        return kinds(value)
    items = [*value.keys(), *value.values()] if isinstance(value, dict) else value if isinstance(value, list) else []
    return set().union(*map(kinds_json, items))


def redact_json(value) -> tuple[object, int]:
    """The same for every string in a decoded JSON value, object keys included."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        pairs = [redact_json(v) for v in value]
        return [v for v, _ in pairs], sum(n for _, n in pairs)
    if isinstance(value, dict):
        out, total = {}, 0
        for key, item in value.items():
            (key, a), (item, b) = redact(key), redact_json(item)
            out[key] = item
            total += a + b
        return out, total
    return value, 0


def main() -> int:
    for line in sys.stdin.buffer:
        sys.stdout.write(redact(line.decode("utf-8", errors="replace"))[0])
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
