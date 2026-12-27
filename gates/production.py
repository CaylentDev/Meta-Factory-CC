"""Release what staging accepted to the simulated production, and take it back if it goes wrong there.

    python -m gates.production --repo . --state DIR

``DIR/staging`` holds the release record and the image store that staging left. Nothing is built here: production pulls the
digests in the record. The order is fixed:

    1. shadow    run the new image on a copy of production's inputs, in a warehouse of its own
    2. record    note the image that is running and the current snapshot of every table
    3. promote   replace the pipeline and run every day in production
    4. check     production must meet the spec, and hold exactly what the shadow run produced
    5. undo      otherwise stop the pipeline, return every table to its recorded snapshot, and start the old image

The judging functions take plain data, so they can be tested without a cluster.
"""
import argparse
import json
import re
import sys
from pathlib import Path

import jsonschema

from gates import paths, testrun, workspace
from gates.redact import redact
from gates.staging import PORT, Staging, StagingFailed, parse

SCHEMA = json.loads((paths.ROOT / "schemas/release.schema.json").read_text())


def judge_shadow(spec: dict, seen: dict) -> list[str]:
    """Why the new image may not reach production. ``seen`` comes from ``Production.shadow``."""
    problems = testrun.thresholds(spec, seen.get("metrics") or {})
    if seen.get("before") is None or seen["before"] != seen.get("after"):
        problems.append("production's tables changed during the shadow run")
    for out in spec["outputs"]:
        name, new, now = out["name"], (seen.get("tables") or {}).get(out["name"]), (seen.get("live") or {}).get(out["name"])
        if not new or not new["rows"]:
            problems.append(f"the shadow run left no rows in {name}")
        elif now and (now["columns"], now["partition_by"]) != (new["columns"], new["partition_by"]):
            # A snapshot holds rows, not the table's shape, so this could not be undone.
            problems.append(f"{name} would change its columns or partitions, which a rollback cannot undo")
    return problems


def judge_production(spec: dict, digest: str, seen: dict) -> list[str]:
    """Why the release must be undone. ``seen`` comes from ``Production.promote``."""
    problems = testrun.thresholds(spec, seen.get("metrics") or {})
    running = seen.get("images") or {}
    for part in ("webserver", "daemon"):
        if not str(running.get(part, "")).endswith("@" + digest):
            problems.append(f"the {part} runs {running.get(part)}, not {digest}")
    done = {p for r in seen.get("runs") or [] if r["status"] == "SUCCESS" for p in r["partitions"]}
    missing = sorted(set(seen.get("days") or []) - done)
    if missing or not done:
        problems.append(f"no successful production run for {', '.join(missing) or 'any day'}")
    for out in spec["outputs"]:
        name = out["name"]
        live, shadow = [((seen.get(k) or {}).get(name) or {}).get("digest") for k in ("tables", "shadow")]
        if not live or live != shadow:
            problems.append(f"{name} differs from what the shadow run produced")
    return problems


def undo_plan(before: dict, now: dict, inputs: set[str]) -> dict:
    """{table: snapshot to return to, or None to drop it}. Inputs belong to the source systems and are never touched."""
    return {name: before.get(name) for name in sorted({*before, *now} - inputs) if before.get(name) != now.get(name)}


class Production(Staging):
    namespace, replicas = "prod-sim", 0

    def __init__(self, state, name: str = "factory-production", keep: bool = False):
        super().__init__(state, name, keep)
        self.live: str | None = None  # the pipeline image in production

    def start(self, repo, record: dict, registry: Path):
        """A cluster with production's stores and no pipeline. A lasting cluster would skip this step."""
        jsonschema.validate(record, SCHEMA)
        self.down()
        self.state.mkdir(parents=True)
        self.up(registry)
        images = {"pipeline": self.image(record), "lakekeeper": f"localhost:{PORT}/lakekeeper@{record['support']['lakekeeper']}"}
        self.acceptance = f"localhost:{PORT}/acceptance@{record['support']['acceptance']}"
        self.deploy(self.export(repo, record["commit"], record["change"]), paths.slug(record["change"]), images)
        self.ready()
        code, log, _ = self.pod(self.namespace, ["python", "accept.py", "bootstrap", "production", "shadow"])
        if code:
            raise StagingFailed(f"the catalog could not be set up: {log[-1500:]}")
        self.days = self.ask("seed")["days"]
        if not self.days or not all(re.fullmatch(r"\d{4}-\d\d-\d\d", d) for d in self.days):
            raise StagingFailed("production has no days to run")

    @staticmethod
    def image(record: dict) -> str:
        return f"localhost:{PORT}/pipeline@{record['digest']}"

    def ask(self, *command, warehouse: str = "production", timeout: int = 600) -> dict:
        """One accept.py command, and what it reported."""
        code, log, _ = self.pod(self.namespace, ["python", "accept.py", *command], timeout=timeout, env={"LAKE_WAREHOUSE": warehouse})
        line = next((text for text in log.splitlines() if text.startswith("OBSERVED ")), None)
        if code or not line:
            raise StagingFailed(f"{command[0]} in {warehouse} failed: {log[-1500:]}")
        return json.loads(line.removeprefix("OBSERVED "))

    def measure(self, slug: str, warehouse: str) -> dict:
        code, _, message = self.pod(self.namespace, ["python", f"evals/{slug}/measure.py", "--out", "/dev/termination-log"], timeout=600, env={"LAKE_WAREHOUSE": warehouse})
        return parse(message) if not code else {}

    # A release --------------------------------------------------------------------------------------------------

    def release(self, record: dict, spec: dict) -> dict:
        """{"status": promoted | refused | rolled back | ROLLBACK FAILED, ...}. Production changes only if the shadow run passed."""
        jsonschema.validate(record, SCHEMA)
        out = {"change": record["change"], "commit": record["commit"], "digest": record["digest"], "previous": self.live and self.live.split("@")[1]}
        try:
            seen = self.shadow(record, spec)
            problems = judge_shadow(spec, seen)
        except StagingFailed as exc:
            seen, problems = {}, [str(exc)]
        out["shadow_metrics"] = seen.get("metrics")
        if problems:
            return {**out, "status": "refused", "problems": problems}
        before, previous = seen["after"], self.live
        out["before"] = before
        try:
            now = self.promote(record, spec, seen["tables"])
            out["metrics"], problems = now["metrics"], judge_production(spec, record["digest"], now)
        except Exception as exc:  # whatever went wrong, production has changed and must be put back
            problems = [redact(f"{type(exc).__name__}: {exc}")[0]]
        if not problems:
            self.live = self.image(record)
            return {**out, "status": "promoted", "problems": [], "after": self.ask("snapshots")}
        try:
            left = self.undo(before, previous, spec, seen["live"])
        except Exception as exc:
            left = [redact(f"{type(exc).__name__}: {exc}")[0]]
        return {**out, "status": "ROLLBACK FAILED" if left else "rolled back", "problems": problems + left}

    def shadow(self, record: dict, spec: dict) -> dict:
        image, slug = self.image(record), paths.slug(record["change"])
        if self.revision(image) != record["commit"]:
            raise StagingFailed("the image was not built from the released commit")
        names, before = [o["name"] for o in spec["outputs"]], self.ask("snapshots")
        seen = {"before": before, "live": self.ask("tables", *[n for n in names if n in before])}
        self.ask("copy", *[i["name"] for i in spec["inputs"]], warehouse="shadow")
        runs = " && ".join(f"python -m factory_runtime.run --pipeline {slug} --partition {day}" for day in self.days)
        code, log, _ = self.pod(self.namespace, ["sh", "-c", runs], timeout=60 * spec["slos"]["staging_run_minutes"] + 300, image=image, env={"LAKE_WAREHOUSE": "shadow"})
        if code:
            raise StagingFailed(f"the shadow run failed: {log[-1500:]}")
        seen["tables"] = self.ask("tables", *names, warehouse="shadow")
        seen["metrics"] = self.measure(slug, "shadow")
        seen["after"] = self.ask("snapshots")
        return seen

    def run_image(self, image: str | None):
        """Stop the pipeline, then start this image if there is one. Two versions never write at the same time."""
        self.k("-n", self.namespace, "scale", "deploy/dagster", "--replicas=0")
        self.k("-n", self.namespace, "wait", "--for=delete", "pod", "-l", "app=dagster", "--timeout=120s")
        if image:
            self.k("-n", self.namespace, "set", "image", "deploy/dagster", f"webserver={image}", f"daemon={image}")
            self.k("-n", self.namespace, "scale", "deploy/dagster", "--replicas=1")
            self.dagster_ready()

    def promote(self, record: dict, spec: dict, shadow: dict) -> dict:
        self.run_image(self.image(record))
        seen = {"days": self.days, "shadow": shadow, "images": self.running()}
        seen["runs"] = self.ask("backfill", *self.days, timeout=1500)["runs"]
        seen["tables"] = self.ask("tables", *[o["name"] for o in spec["outputs"]])
        seen["metrics"] = self.measure(paths.slug(record["change"]), "production")
        return seen

    def undo(self, before: dict, previous: str | None, spec: dict, live: dict) -> list[str]:
        """Put production back as it was. Returns what is still different, which must be nothing."""
        self.run_image(None)
        after = self.ask("restore", json.dumps(undo_plan(before, self.ask("snapshots"), {i["name"] for i in spec["inputs"]})))
        problems = [f"{name} is at snapshot {after.get(name)}, not {before.get(name)}" for name in sorted({*before, *after}) if before.get(name) != after.get(name)]
        # The snapshot IDs say that the pointer moved. Reading the rows again says that they are the same rows.
        now = self.ask("tables", *live) if not problems and live else {}
        problems += [f"{name} does not hold the rows it held before" for name in live if not problems and now[name]["digest"] != live[name]["digest"]]
        self.run_image(previous)
        return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--state", required=True)
    args = ap.parse_args(argv)
    left = Path(args.state) / "staging"
    record = json.loads((left / "release.json").read_text())
    production = Production(args.state)
    try:
        production.start(args.repo, record, left / "registry")
        result = production.release(record, workspace.read_spec(args.repo, record["commit"], record["change"]))
    except StagingFailed as exc:
        result = {"status": "refused", "problems": [f"production could not be set up: {exc}"]}
    finally:
        production.down()
    Path(args.state, "production.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "promoted" else 1


if __name__ == "__main__":
    sys.exit(main())
