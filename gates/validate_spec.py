"""Usage: python -m gates.validate_spec changes/<id> [...]"""
import sys

from gates.specdoc import SpecError, load_manifest, load_spec


def main(folders) -> int:
    failed = not folders
    if failed:
        print("no change folder given", file=sys.stderr)
    try:
        load_manifest("factory-manifest.yaml")
    except (SpecError, OSError) as exc:
        failed = True
        print(f"factory-manifest.yaml: {exc}", file=sys.stderr)
    for folder in folders:
        try:
            load_spec(folder)
            print(f"{folder}: ok")
        except (SpecError, OSError) as exc:
            failed = True
            for line in getattr(exc, "problems", [str(exc)]):
                print(f"{folder}: {line}", file=sys.stderr)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
