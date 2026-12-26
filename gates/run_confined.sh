#!/usr/bin/env bash
# Run a command as an unprivileged user in a workspace where only the allowed folders can be written.
#
#   run_confined.sh [--gateway SOCKET | --offline] [--managed DIR] [--hide DIR]... [--read-only] WORKSPACE USER [ALLOWED_DIR...] -- COMMAND [ARG...]
#
# Needs root. The whole workspace is mounted read-only in a private mount namespace, then each allowed folder is
# mounted back writable. File ownership does not matter, and neither do symlinks, because the kernel refuses the write.
#
#   --gateway  gives the command a network of its own with nothing on it but 127.0.0.1:8787, which leads to this socket
#   --offline  gives it a network with nothing on it at all
#   --managed  mounts DIR/managed-settings.json and DIR/path_guard.py where Claude Code and its hook expect them
#   --hide     covers a folder, such as the full repository, so that the command cannot read it
#   --read-only  allows no folder at all; without it, naming no folder is an error
set -euo pipefail

if [ "${FACTORY_CONFINED:-}" != 1 ]; then
  [ "$(id -u)" = 0 ] || { echo "run_confined: must run as root" >&2; exit 97; }
  net=(); for arg in "$@"; do case $arg in --gateway|--offline) net=(--net);; --) break;; esac; done
  # The process namespace makes sure nothing the command started outlives it.
  exec env FACTORY_CONFINED=1 unshare --mount --propagation private --pid --fork --kill-child --mount-proc "${net[@]}" -- "$0" "$@"
fi

fail() { echo "run_confined: $1" >&2; exit 97; }
gateway=; managed=; hidden=(); read_only=; offline=
while :; do
  case "${1:-}" in
    --gateway) gateway=$(realpath -e "$2"); shift 2 ;;
    --managed) managed=$(realpath -e "$2"); shift 2 ;;
    --hide) hidden+=("$(realpath -e "$2")"); shift 2 ;;
    --offline) offline=1; shift ;;
    --read-only) read_only=1; shift ;;
    *) break ;;
  esac
done

workspace=$(realpath -e "$1"); user=$2; shift 2
id -u "$user" >/dev/null
[ "$(id -u "$user")" != 0 ] || fail "refusing to run as root"

allowed=()
while [ $# -gt 0 ] && [ "$1" != -- ]; do allowed+=("$1"); shift; done
[ "${1:-}" = -- ] && [ $# -gt 1 ] || fail "bad arguments"
[ $(( ${#allowed[@]} > 0 )) != "${read_only:-0}" ] || fail "name the writable folders, or say --read-only"
shift

mount --bind "$workspace" "$workspace"
for dir in "${allowed[@]}"; do
  real=$(realpath -e "$workspace/$dir")
  # A symlinked allowed folder could reopen a protected one, so the path must be exactly where it claims to be.
  [ "$real" = "$workspace/$dir" ] && [ -d "$real" ] || fail "$dir is not a plain folder"
  mount --bind "$real" "$real"
done
mount -o remount,bind,ro "$workspace"

if [ -n "$managed" ]; then
  for pair in managed-settings.json:/etc/claude-code path_guard.py:/opt/factory; do
    target=${pair#*:}
    mkdir -p "$target"
    mount -t tmpfs -o mode=0755 factory "$target"
    # A missing file stays missing: the settings then block every write, and a test relies on that.
    [ ! -e "$managed/${pair%%:*}" ] || install -m 0644 "$managed/${pair%%:*}" "$target/"
    mount -o remount,ro "$target"
  done
  [ -s /etc/claude-code/managed-settings.json ] || fail "no managed settings"
fi

here=$(dirname "$(realpath -e "$0")")
if [ -n "$offline" ]; then
  python3 -I "$here/forward.py" --loopback-only
elif [ -n "$gateway" ]; then
  exec {ready}< <(exec python3 -I "$here/forward.py" 8787 "$gateway" "$(id -u "$user")" "$(id -g "$user")")
  read -r -t 10 -u "$ready" line && [ "$line" = ready ] || fail "the gateway forwarder did not start"
  exec {ready}<&-
fi

for dir in "${hidden[@]}"; do
  case "$workspace/" in "$dir"/*) fail "$dir contains the workspace" ;; esac
  mount -t tmpfs -o mode=0700 factory "$dir"
done

cd "$workspace"
unset FACTORY_CONFINED
exec setpriv --reuid "$user" --regid "$(id -g "$user")" --clear-groups --no-new-privs --bounding-set=-all --inh-caps=-all -- "$@"
