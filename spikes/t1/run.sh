#!/usr/bin/env bash
# See README.md. Prints a results table and fails if any check fails.
set -euo pipefail
cd "$(dirname "$0")"
out=${1:-/tmp/t1}; mkdir -p "$out"; : > "$out/results.md"
start=$SECONDS
note() { echo "| $1 | $2 |" | tee -a "$out/results.md"; }
used() { free -m | awk '/^Mem/{print $2-$7}'; }
k() { kubectl --context kind-t1 "$@"; }

diagnose() {
  code=$?
  kill "$sampler" 2>/dev/null || true
  if [ $code != 0 ]; then
    k get pods -A -o wide || true
    for d in postgres s3 lakekeeper dagster; do echo "== $d"; k -n staging logs "deploy/$d" --all-containers --tail=30 || true; done
    k -n staging get events --sort-by=.lastTimestamp | tail -20 || true
  fi
  exit $code
}
base=$(used); echo "$base" > "$out/peak"
( while sleep 2; do u=$(used); [ "$u" -gt "$(cat "$out/peak")" ] && echo "$u" > "$out/peak"; done ) & sampler=$!
trap diagnose EXIT

docker build -q --target lakekeeper -t t1-lakekeeper:dev image & a=$!
docker build -q --target pipeline -t t1-pipeline:dev image & b=$!
kind create cluster --name t1 --image kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5 --wait 120s & c=$!
wait $a; wait $b; wait $c
note "Images built and cluster ready" "$((SECONDS - start)) s"
kind load docker-image --name t1 t1-lakekeeper:dev t1-pipeline:dev

k create namespace staging; k create namespace prod-sim
k -n staging apply -f stack.yaml
k -n prod-sim apply -f prod-sim.yaml
k -n staging rollout status --timeout=180s deploy/postgres deploy/s3 deploy/lakekeeper deploy/dagster
k -n prod-sim rollout status --timeout=60s deploy/prod-store
note "All services ready" "$((SECONDS - start)) s"

pod() { # pod NAMESPACE NAME COMMAND... : run once in the pipeline image and return its exit code
  local ns=$1 name=$2; shift 2
  k -n "$ns" run "$name" --image=t1-pipeline:dev --image-pull-policy=Never --restart=Never --attach --rm --quiet --env="V=${V:-1}" --command -- "$@"
}
pod staging bootstrap python lake.py bootstrap
materialize() { V=$2 pod staging "$1" dagster asset materialize -f defs.py --select enriched --partition 2026-01-03 2>&1 | tail -5; }
materialize run1 1; pod staging check1 python lake.py check 1
materialize run2 1; pod staging check2 python lake.py check 1
materialize run3 2; pod staging check3 python lake.py check 2
note "Three dbt runs in Dagster, 1,000 distinct rows each time" "pass"
pod staging rollback python lake.py rollback
note "Rollback of the dbt-written table restores the first values" "pass"

probe="import sys,urllib.request as u
try: print('REACHED', u.urlopen('http://prod-store.prod-sim.svc.cluster.local:8333/', timeout=8).status)
except Exception as e: print('REFUSED', type(e).__name__, e)"
control=$(pod prod-sim control python -c "$probe"); echo "control: $control"
[[ $control == *"REACHED 200"* ]] || { echo "the control pod could not reach the store, so the test proves nothing"; exit 1; }
blocked=$(pod staging probe python -c "$probe"); echo "staging: $blocked"
[[ $blocked == *REFUSED* && $blocked != *REACHED* ]] || { echo "staging reached the production store"; exit 1; }
# A DNS failure would also look like a refusal, so require that the name resolved.
[[ $blocked != *"Name or service not known"* && $blocked != *"name resolution"* ]] || { echo "blocked by DNS, not by policy"; exit 1; }
note "Staging pod cannot reach the production store; control pod can" "pass"

note "Total time" "$((SECONDS - start)) s"
note "Memory in use before" "$base MB"
note "Peak memory in use" "$(cat "$out/peak") MB of $(free -m | awk '/^Mem/{print $2}') MB"
note "CPUs" "$(nproc)"
note "Disk used" "$(df -h --output=used,avail / | tail -1 | awk '{print $1" used, "$2" free"}')"
