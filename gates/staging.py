"""Deploy a verified commit to a throwaway cluster, exercise it, and hand the observations to G5.

    python -m gates.staging --repo . --rev SHA --change changes/0002-claims-enrichment --state DIR

``Staging(state).accept`` is the ``accept`` step of gates/factory.py. Needs Docker, kind, kubectl and tofu. The pipeline's
code runs only inside the cluster, never in this process, which reads its output as data.
"""
import argparse
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import jsonschema

from gates import g5, lock, paths, workspace
from gates.gitio import commit_sha, git
from gates.redact import redact
from gates.verdict import Verdict

NODE = "kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"
REGISTRY = "registry:3@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586"
PORT = 5001
# Tries for so many seconds. With a third argument, stops once ten tries in a row got through.
# Connects by address, so a name lookup that fails can't pass for a blocked connection.
PROBE = """import socket, sys, time
out, end = "", time.time() + float(sys.argv[2])
while time.time() < end:
    try:
        socket.create_connection((sys.argv[1], 8333), 0.5).close(); out += "R"
    except OSError:
        out += "x"
    if len(sys.argv) > 3 and out.endswith("R" * 10):
        break
    time.sleep(0.1)
print("probe=" + out + " " + str(time.time()))"""
# A new pod can start before the cluster has set up its name lookups and network rules. Waits for both stores, for a limited time.
REACH = """import os, socket, sys, time, urllib.parse
end, last = time.time() + float(sys.argv[1]), ""
for name in (os.environ["S3_HOST"], urllib.parse.urlsplit(os.environ["LAKE_CATALOG"]).netloc):
    host, port = name.split(":")
    while True:
        try:
            socket.create_connection((host, int(port)), 2).close(); break
        except OSError as exc:
            last = f"{name}: {exc}"
        if time.time() > end:
            sys.exit(f"no connection to {last}")
        time.sleep(0.5)
print(f"stores answer; last failure: {last or 'none'}")"""


class StagingFailed(RuntimeError):
    """``fixable`` when the pipeline's own code is to blame."""

    def __init__(self, message: str, fixable: bool = False):
        super().__init__(redact(message)[0])
        self.fixable = fixable


def sh(*args, timeout: int = 300, stdin: str | None = None, env: dict | None = None, check: bool = True) -> str:
    try:
        run = subprocess.run([str(a) for a in args], input=stdin, capture_output=True, text=True, errors="replace", timeout=timeout, env={**os.environ, **(env or {})})
    except subprocess.TimeoutExpired:
        raise StagingFailed(f"{args[0]} {args[1]} gave no answer in {timeout} seconds") from None
    if check and run.returncode:
        raise StagingFailed(f"{args[0]} {args[1]} failed: {(run.stderr or run.stdout)[-1500:]}")
    return run.stdout


class Staging:
    namespace, replicas = "staging", 1

    def __init__(self, state, name: str = "factory-staging", keep: bool = False, save: bool = False):
        """``keep`` leaves the cluster running. ``save`` keeps an accepted change's images, for gates/production.py."""
        self.state, self.name, self.keep, self.save = Path(state).resolve() / self.namespace, name, keep, save
        self.kubeconfig, self.context, self.count = self.state / "kubeconfig", f"kind-{name}", 0
        self.secrets = {k: secrets.token_hex(20) for k in ("pg_password", "s3_key_id", "s3_key_secret", "hash_key")}

    # The gate ---------------------------------------------------------------------------------------------------

    def accept(self, run) -> Verdict:
        """The G5 step of a factory run."""
        return self.judge(run.repo, run.head, run.change, run.spec, g5.lock_digest(run.lock))

    def judge(self, repo, head: str, change: str, spec: dict, lock_sha256: str) -> Verdict:
        self.down()
        self.state.mkdir(parents=True)
        try:
            seen = self.observe(repo, head, change, spec)
            if self.save:
                sh("docker", "cp", f"{self.name}-registry:/var/lib/registry", self.state / "registry", timeout=900)
        except StagingFailed as exc:
            return Verdict("G5", [str(exc)], fixable=exc.fixable)
        finally:
            if not self.keep:
                self.down(files=False)
        (self.state / "observations.json").write_text(json.dumps(seen, indent=2) + "\n")
        verdict = g5.judge(spec, change, head, seen)
        if verdict.passed:
            record = g5.release(change, spec, head, lock_sha256, seen, verdict)
            jsonschema.validate(record, json.loads((paths.ROOT / "schemas/release.schema.json").read_text()))
            (self.state / "release.json").write_text(json.dumps(record, indent=2) + "\n")
        else:
            shutil.rmtree(self.state / "registry", ignore_errors=True)
        return verdict

    # Cluster ----------------------------------------------------------------------------------------------------

    def k(self, *args, **kw) -> str:
        return sh("kubectl", "--kubeconfig", self.kubeconfig, "--context", self.context, *args, **kw)

    def down(self, files: bool = True):
        """Remove the cluster and everything secret. The observations stay unless ``files`` is set."""
        sh("kind", "delete", "cluster", "--name", self.name, "--kubeconfig", self.kubeconfig, check=False)
        sh("docker", "rm", "-f", "-v", f"{self.name}-registry", check=False)
        shutil.rmtree(self.state / "work", ignore_errors=True)
        self.kubeconfig.unlink(missing_ok=True)
        if files:
            shutil.rmtree(self.state, ignore_errors=True)

    def up(self, registry: Path | None = None):
        """``registry`` is the folder that ``save`` left. Images are found by digest, so what is pulled is what was pushed."""
        stored = ["-v", f"{registry.resolve(strict=True)}:/var/lib/registry"] if registry else []
        sh("docker", "run", "-d", "--name", f"{self.name}-registry", "-p", f"127.0.0.1:{PORT}:5000", *stored, REGISTRY)
        sh("kind", "create", "cluster", "--name", self.name, "--image", NODE, "--kubeconfig", self.kubeconfig, "--wait", "120s", timeout=600)
        sh("docker", "network", "connect", "kind", f"{self.name}-registry")
        node, folder = f"{self.name}-control-plane", f"/etc/containerd/certs.d/localhost:{PORT}"
        sh("docker", "exec", node, "mkdir", "-p", folder)
        sh("docker", "exec", "-i", node, "cp", "/dev/stdin", f"{folder}/hosts.toml", stdin=f'[host."http://{self.name}-registry:5000"]\n')

    def export(self, repo, head: str, change: str) -> Path:
        """The commit's own files and nothing else, so what is built is what was reviewed."""
        work, slug = self.state / "work", paths.slug(change)
        with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", head, "--", "infra", "fixtures", f"pipelines/{slug}", f"evals/{slug}"))) as tar:
            tar.extractall(work, filter="data")
        return work

    def build(self, work: Path, target: str, head: str, slug: str) -> str:
        """Build and push one image. Returns name@digest, as the registry reports it."""
        tag = f"localhost:{PORT}/{target}:{head}"
        sh("docker", "build", "-q", "--provenance=false", "--target", target, "--build-arg", f"REVISION={head}", "--build-arg", f"PIPELINE={slug}",
           "-f", work / "infra/image/Dockerfile", "-t", tag, work, timeout=1200, env={"DOCKER_BUILDKIT": "1"})
        sh("docker", "push", "-q", tag, timeout=600)
        found = [d for d in json.loads(sh("docker", "image", "inspect", tag))[0]["RepoDigests"] if d.startswith(f"localhost:{PORT}/{target}@")]
        if len(found) != 1:
            raise StagingFailed(f"no single digest for the {target} image: {found}")
        return found[0]

    def deploy(self, work: Path, slug: str, images: dict):
        where = work / "infra/staging"
        env = {"TF_IN_AUTOMATION": "1", "TF_VAR_kubeconfig": str(self.kubeconfig), "TF_VAR_context": self.context, "TF_VAR_pipeline": slug,
               "TF_VAR_pipeline_image": images["pipeline"], "TF_VAR_lakekeeper_image": images["lakekeeper"], "TF_VAR_secrets": json.dumps(self.secrets),
               "TF_VAR_namespace": self.namespace, "TF_VAR_dagster_replicas": str(self.replicas)}
        sh("tofu", f"-chdir={where}", "init", "-input=false", "-no-color", "-lockfile=readonly", env=env)
        sh("tofu", f"-chdir={where}", "apply", "-auto-approve", "-input=false", "-no-color", env=env, timeout=600)

    def ready(self):
        for d in ("postgres", "s3", "lakekeeper", "collector"):
            self.k("-n", self.namespace, "rollout", "status", f"deploy/{d}", "--timeout=240s", timeout=300)

    def dagster_ready(self):
        try:
            self.k("-n", self.namespace, "rollout", "status", "deploy/dagster", "--timeout=180s", timeout=240)
        except StagingFailed:
            log = self.k("-n", self.namespace, "logs", "deploy/dagster", "-c", "webserver", "--tail=30", check=False)
            raise StagingFailed(f"Dagster did not start with this pipeline: {log[-1500:]}", fixable=True) from None

    def pod(self, namespace: str, command: list[str], timeout: int = 300, wait: bool = True, image: str = "", env: dict | None = None, stores: bool = True) -> str | tuple[int, str, str]:
        """Run a command once, in the acceptance image unless another is named. Returns (exit code, log, termination message), or the pod's name if not waiting.

        Pods beside the stores first wait until they can reach them. ``stores=False`` starts at once, which the network probes need."""
        self.count += 1
        name = f"accept-{self.count}"
        settings = [{"configMapRef": {"name": "pipeline"}}, {"secretRef": {"name": "pipeline"}}] if namespace == self.namespace else []
        spec = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": namespace}, "spec": {
            "restartPolicy": "Never", "enableServiceLinks": False, "automountServiceAccountToken": False,
            "initContainers": [{"name": "reach", "image": image or self.acceptance, "command": ["python", "-c", REACH, "60"], "envFrom": settings}] if settings and stores else [],
            "containers": [{"name": "main", "image": image or self.acceptance, "command": command, "envFrom": settings,
                            "env": [{"name": k, "value": v} for k, v in (env or {}).items()]}]}}
        self.k("create", "-f", "-", stdin=json.dumps(spec))
        return self.finish(namespace, name, timeout) if wait else name

    def finish(self, namespace: str, name: str, timeout: int = 300) -> tuple[int, str, str]:
        end = time.time() + timeout
        while time.time() < end:
            status = json.loads(self.k("-n", namespace, "get", "pod", name, "-o", "json"))["status"]
            if status.get("phase") in ("Succeeded", "Failed"):
                for c in status.get("initContainerStatuses", []):
                    if (c["state"].get("terminated") or {}).get("exitCode") != 0:
                        raise StagingFailed(f"pod {name} could not reach the stores: {self.k('-n', namespace, 'logs', name, '-c', 'reach', check=False)[-500:]}")
                ended = status["containerStatuses"][0]["state"]["terminated"]
                return ended["exitCode"], self.k("-n", namespace, "logs", name, "-c", "main"), ended.get("message", "")
            time.sleep(0.5)
        raise StagingFailed(f"pod {name} did not finish in {timeout} seconds")

    # Observations -----------------------------------------------------------------------------------------------

    def observe(self, repo, head: str, change: str, spec: dict) -> dict:
        slug, work = paths.slug(change), self.export(repo, head, change)
        self.up()
        images = {target: self.build(work, target, head, slug) for target in ("lakekeeper", "pipeline", "acceptance")}
        self.acceptance = images["acceptance"]
        name, digest = images["pipeline"].split("@")
        seen = {"image": name, "digest": digest, "support": {t: images[t].split("@")[1] for t in ("lakekeeper", "acceptance")}, "revision": self.revision(images["pipeline"])}
        self.deploy(work, slug, images)
        self.ready()
        self.k("-n", "prod-sim", "rollout", "status", "deploy/prod-store", "--timeout=120s")
        self.dagster_ready()
        code, log, _ = self.pod("staging", ["python", "accept.py", "bootstrap"])
        if code:
            raise StagingFailed(f"the catalog could not be set up: {log[-1500:]}")

        seen["images"] = self.running()
        seen["network"] = self.network()
        limit = 3 * 60 * (spec["slos"]["staging_run_minutes"] + 5)
        code, log, _ = self.pod("staging", ["python", "accept.py", "run", *[o["name"] for o in spec["outputs"]]], timeout=limit)
        line = next((text for text in log.splitlines() if text.startswith("OBSERVED ")), None)
        if code or not line:
            raise StagingFailed(f"the acceptance run ended without a report: {log[-1500:]}")
        seen.update(json.loads(line.removeprefix("OBSERVED ")))
        # The tests' own program, now reading the tables that staging wrote.
        code, log, message = self.pod("staging", ["python", f"evals/{slug}/measure.py", "--out", "/dev/termination-log"], timeout=600)
        seen["metrics"] = parse(message) if not code else {}
        seen.update(self.telemetry())
        seen["leaks"] = self.leaks(seen)
        return seen

    def revision(self, image: str) -> str | None:
        sh("docker", "pull", "-q", image)
        return (json.loads(sh("docker", "image", "inspect", image))[0]["Config"]["Labels"] or {}).get("org.opencontainers.image.revision")

    def running(self) -> dict:
        """{container: image ID the node reports} for the deployed pipeline. Pods that run different images are all named."""
        pods = json.loads(self.k("-n", self.namespace, "get", "pods", "-l", "app=dagster", "-o", "json"))["items"]
        found: dict[str, set[str]] = {}
        for c in (c for p in pods for c in p["status"].get("containerStatuses", [])):
            found.setdefault(c["name"], set()).add(c["imageID"])
        return {name: ids.pop() if len(ids) == 1 else f"[{', '.join(sorted(ids))}]" for name, ids in found.items()}

    def network(self) -> dict:
        store = self.k("-n", "prod-sim", "get", "service", "prod-store", "-o", "jsonpath={.spec.clusterIP}")

        def read(result) -> tuple[str, float]:
            line = next((text for text in result[1].splitlines() if text.startswith("probe=")), "probe= 0")
            tries, ended = line.removeprefix("probe=").split(" ")
            return tries, float(ended)

        def probe(namespace: str, seconds: int, *until: str, wait: bool = True):
            result = self.pod(namespace, ["python", "-c", PROBE, store, str(seconds), *until], wait=wait, stores=False)
            return read(result)[0] if wait else result
        out = {"control": probe("prod-sim", 60, "reached"), "staging": [probe("staging", 6) for _ in range(5)]}
        # Both keep trying while the production store is replaced by a new pod. The control shows when the new pod answers.
        watchers = {"staging": probe("staging", 70, wait=False), "prod-sim": probe("prod-sim", 45, wait=False)}
        for namespace, name in watchers.items():
            self.k("-n", namespace, "wait", "--for=jsonpath={.status.phase}=Running", f"pod/{name}", "--timeout=60s")
        self.k("-n", "prod-sim", "rollout", "restart", "deploy/prod-store")
        out["restart_control"], control_ended = read(self.finish("prod-sim", watchers["prod-sim"]))
        out["restart"], ended = read(self.finish("staging", watchers["staging"]))
        out["restart_covered"] = 0 < control_ended < ended
        return out

    def telemetry(self) -> dict:
        time.sleep(2)  # the collector writes its files every 200 ms
        read = lambda name: [json.loads(line) for line in self.k("-n", "staging", "exec", "deploy/collector", "-c", "reader", "--", "cat", f"/data/{name}.jsonl").splitlines()]
        records = [r for line in read("lineage") for a in line["resourceLogs"] for b in a["scopeLogs"] for r in b["logRecords"]]
        spans = [s for line in read("traces") for a in line["resourceSpans"] for b in a["scopeSpans"] for s in b["spans"]]
        return {"lineage": [json.loads(r["body"]["stringValue"]) for r in records],
                "spans": [{**{a["key"]: a["value"].get("stringValue") for a in s["attributes"]}, "ok": s["status"].get("code") == 1} for s in spans]}

    def leaks(self, seen: dict) -> dict:
        """How many lines of each log hold an identifier or one of this cluster's secrets. Never the lines themselves."""
        texts = {f"logs of {d}": self.k("-n", "staging", "logs", f"deploy/{d}", "--all-containers", "--tail=-1") for d in ("postgres", "s3", "lakekeeper", "collector", "dagster")}
        # Both Dagster containers write to the same folder.
        texts["Dagster's run logs"] = self.k("-n", "staging", "exec", "deploy/dagster", "-c", "daemon", "--", "sh", "-c", "find /tmp/dagster -type f -exec cat {} +")
        texts["Dagster's database"] = self.k("-n", "staging", "exec", "deploy/postgres", "--", "pg_dump", "-U", "postgres", "dagster")
        texts["telemetry"] = "\n".join(json.dumps(x) for x in seen["lineage"] + seen["spans"])
        needles = [seen["expected"]["marker"], *self.secrets.values()]
        found = {where: sum(any(n in line for n in needles) or redact(line)[1] > 0 for line in text.splitlines()) for where, text in texts.items()}
        # An empty log here means it was not read, not that it is clean.
        return {**found, **{where: None for where in ("Dagster's run logs", "Dagster's database", "telemetry") if not texts[where].strip()}}


def parse(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--rev", required=True)
    ap.add_argument("--change", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--keep", action="store_true", help="leave the cluster running")
    args = ap.parse_args(argv)
    head = commit_sha(args.repo, args.rev)
    digest = g5.lock_digest(lock.record(args.repo, head))
    verdict = Staging(args.state, keep=args.keep).judge(args.repo, head, args.change.rstrip("/"), workspace.read_spec(args.repo, head, args.change), digest)
    print(json.dumps(verdict.as_dict(), indent=2))
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    sys.exit(main())
