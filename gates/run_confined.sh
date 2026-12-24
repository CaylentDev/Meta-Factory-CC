#!/usr/bin/env bash
# Run a command as an unprivileged user in a workspace where only the allowed folders can be written.
#
#   run_confined.sh WORKSPACE USER ALLOWED_DIR [ALLOWED_DIR...] -- COMMAND [ARG...]
#
# Needs root. The whole workspace is mounted read-only in a private mount namespace, then each allowed folder is
# mounted back writable. File ownership does not matter, and neither do symlinks, because the kernel refuses the write.
set -euo pipefail

if [ "${FACTORY_CONFINED:-}" != 1 ]; then
  [ "$(id -u)" = 0 ] || { echo "run_confined: must run as root" >&2; exit 97; }
  exec env FACTORY_CONFINED=1 unshare --mount --propagation private -- "$0" "$@"
fi

workspace=$(realpath -e "$1"); user=$2; shift 2
id -u "$user" >/dev/null
[ "$(id -u "$user")" != 0 ] || { echo "run_confined: refusing to run as root" >&2; exit 97; }

allowed=()
while [ $# -gt 0 ] && [ "$1" != -- ]; do allowed+=("$1"); shift; done
[ "${1:-}" = -- ] && [ $# -gt 1 ] && [ ${#allowed[@]} -gt 0 ] || { echo "run_confined: bad arguments" >&2; exit 97; }
shift

mount --bind "$workspace" "$workspace"
for dir in "${allowed[@]}"; do
  real=$(realpath -e "$workspace/$dir")
  # A symlinked allowed folder could reopen a protected one, so the path must be exactly where it claims to be.
  [ "$real" = "$workspace/$dir" ] && [ -d "$real" ] || { echo "run_confined: $dir is not a plain folder" >&2; exit 97; }
  mount --bind "$real" "$real"
done
mount -o remount,bind,ro "$workspace"

cd "$workspace"
unset FACTORY_CONFINED
exec setpriv --reuid "$user" --regid "$(id -g "$user")" --clear-groups --no-new-privs --bounding-set=-all --inh-caps=-all -- "$@"
