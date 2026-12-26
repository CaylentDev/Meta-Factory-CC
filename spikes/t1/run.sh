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
    k get networkpolicy -A || true; k -n kube-system logs -l app=kindnet --tail=40 || true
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

note "Pipeline finished" "$((SECONDS - start)) s"
note "Memory in use before" "$base MB"
note "Peak memory in use" "$(cat "$out/peak") MB of $(free -m | awk '/^Mem/{print $2}') MB"
note "CPUs" "$(nproc)"
note "Disk used" "$(df -h --output=used,avail / | tail -1 | awk '{print $1" used, "$2" free"}')"

# Try the production store every half second from the moment the pod starts. R = reached, x = refused.
# It connects by address, so a name lookup that fails can't pass for a blocked connection.
store=$(k -n prod-sim get service prod-store -o jsonpath='{.spec.clusterIP}')
probe='import socket, sys, time
out = ""
for _ in range(int(sys.argv[2])):
    try:
        socket.create_connection((sys.argv[1], 8333), 1).close()
        out += "R"
    except OSError:
        out += "x"
    time.sleep(0.5)
print("probe=" + out)'
timeline() { pod "$1" "$2" python -c "$probe" "$store" "$3" | sed -n 's/^probe=//p'; } # timeline NAMESPACE NAME TRIES

only_reached() { [[ $1 =~ ^R+$ ]]; }
only_refused() { [[ $1 =~ ^x+$ ]]; }

t=$(timeline prod-sim control1 6); echo "control: $t"
only_reached "$t" || { echo "the control pod could not reach the store, so the test proves nothing"; exit 1; }

t=$(timeline staging egress1 24); echo "egress rule only: $t"
note "Egress rule on staging alone, from pod start" "\`$t\`"
egress=$t

k -n prod-sim apply -f prod-ingress.yaml
sleep 5
t=$(timeline prod-sim control2 6); echo "control with ingress rule: $t"
only_reached "$t" || { echo "the ingress rule also blocks production's own pods"; exit 1; }
for i in 1 2 3 4 5; do
  t=$(timeline staging "both$i" 6); echo "both rules, new pod $i: $t"
  only_refused "$t" || { echo "staging reached the production store with both rules in place"; exit 1; }
done
note "Egress and ingress rules, five new pods, from pod start" "never reached"

# The ingress rule must not be hiding an egress rule that does nothing.
[[ $egress =~ x{8}$ ]] || { echo "the egress rule never took effect"; exit 1; }

note "Total time" "$((SECONDS - start)) s"
