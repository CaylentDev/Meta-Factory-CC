"""Read and validate manifests and specs. Nothing downstream parses these files itself."""
import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from gates import paths

SCHEMAS = paths.ROOT / "schemas"


class SpecError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate keys. Plain YAML keeps the last one, which can hide a value."""


def _mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise SpecError([f"duplicate key {key!r} on line {key_node.start_mark.line + 1}"])
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_yaml(text: str):
    try:
        return yaml.load(text, Loader=_StrictLoader)
    except yaml.YAMLError as exc:
        raise SpecError([f"invalid YAML: {exc}"]) from exc


def frontmatter(markdown: str) -> str:
    """The raw text between the opening and closing ``---`` lines."""
    lines = markdown.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        raise SpecError(["spec.md must start with a '---' frontmatter block"])
    for i, line in enumerate(lines[1:], start=1):
        if line.rstrip() == "---":
            return "".join(lines[1:i])
    raise SpecError(["frontmatter block is not closed"])


def _schema_problems(data, name: str):
    validator = Draft202012Validator(json.loads((SCHEMAS / name).read_text()))
    for err in sorted(validator.iter_errors(data), key=lambda e: list(map(str, e.path))):
        yield f"{'/'.join(map(str, err.path)) or '(root)'}: {err.message}"


def load_manifest(path) -> dict:
    data = load_yaml(Path(path).read_text())
    problems = list(_schema_problems(data, "factory-manifest.schema.json"))
    if problems:
        raise SpecError(problems)
    return data


def load_spec(folder) -> dict:
    """Load ``spec.md`` from a change folder, check it fully, and return its frontmatter."""
    folder = Path(folder)
    block = frontmatter((folder / "spec.md").read_text())
    copy = folder / "spec.yaml"
    if not copy.exists() or copy.read_text() != block:
        raise SpecError(["spec.yaml is missing or differs from the spec.md frontmatter"])
    data = load_yaml(block)
    problems = list(_schema_problems(data, "spec.schema.json"))
    if problems:
        raise SpecError(problems)
    problems = list(_semantic_problems(data, folder.name))
    if problems:
        raise SpecError(problems)
    return data


def _semantic_problems(spec: dict, folder_name: str):
    if spec["id"] != folder_name:
        yield f"id {spec['id']!r} does not match folder {folder_name!r}"
    protected = paths.baseline() + spec["protected_paths"]
    for allowed in spec["allowed_paths"]:
        bad = paths.problem(allowed.removesuffix("/**"))
        if bad:
            yield f"allowed path {allowed!r} {bad}"
        hit = next((p for p in protected if paths.overlap(allowed, p)), None)
        if hit:
            yield f"allowed path {allowed!r} overlaps protected path {hit!r}"
    for field, key in (("acceptance_criteria", "id"), ("evals", "id"), ("inputs", "name"), ("outputs", "name"), ("concerns", "id")):
        values = [item[key] for item in spec.get(field, [])]
        for value in sorted({v for v in values if values.count(v) > 1}):
            yield f"{field}: {value!r} appears more than once"
    for concern in spec.get("concerns", []):
        if concern["policy_area"] not in spec["owners"]["policy_owners"]:
            yield f"concern {concern['id']} names policy area {concern['policy_area']!r}, which has no owner"
