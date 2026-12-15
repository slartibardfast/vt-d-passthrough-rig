#!/usr/bin/env bash
# Run `host-lifecycle software --check` only while no guest is alive.
#
# The no-gate-while-guest rule has been broken repeatedly (plan/0012/REMEDIATION.md decision 6), so
# it is mechanical: ask guest-running.sh's live-process check first. The check is derived from the
# live process, not a lock file that can go stale. Usage: software-check-no-guest.sh [HOST_ROOT]
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
HOST=${1:-$RIG/../../../}
CHECKER=${GUEST_CHECKER:-$RIG/guest-running.sh}
HL=${HOST_LIFECYCLE:-host-lifecycle}

if "$CHECKER" check >/dev/null 2>&1; then
  printf 'refusing: a guest is running; stop it before running software --check\n' >&2
  exit 2
fi
exec "$HL" software --check "$HOST"
