#!/usr/bin/env bash
# graft-deploy.sh - the entry point the task texts name.
#
# Two shapes, because a verification has to be re-runnable. `--verify-mounted --mount DIR` reads a volume
# somebody else attached, which is what a human mid-investigation wants. `--verify-image --image FILE`
# attaches the image itself, reads it, and releases it, which is what a re-deriver needs: the earlier
# form could only be satisfied while a mount happened to exist, so a receipt written beside a live mount
# aged into a claim no later run could re-establish, and five stacked read-only attachments at one mount
# point on 2026-12-07 showed how quiet the wrong answer there can be.
set -euo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

if [ "${1:-}" = "--verify-image" ]; then
  shift
  IMAGE="" BUILT="" RECORD="" ROLLBACK="" MOUNT=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --image) IMAGE=${2:-}; shift 2;;
      --built) BUILT=${2:-}; shift 2;;
      --record) RECORD=${2:-}; shift 2;;
      --rollback) ROLLBACK=${2:-}; shift 2;;
      --at) MOUNT=${2:-}; shift 2;;
      *) printf 'unknown argument: %s\nusage: graft-deploy.sh --verify-image --image FILE --built FILE --record FILE [--rollback FILE] [--at MOUNTPOINT]\n' "$1" >&2; exit 2;;
    esac
  done
  for needed in IMAGE BUILT RECORD; do
    [ -n "${!needed}" ] || { printf 'missing --%s\n' "$(printf '%s' "$needed" | tr 'A-Z' 'a-z')" >&2; exit 2; }
  done
  test -f "$IMAGE" || { printf 'no image at %s\n' "$IMAGE" >&2; exit 2; }
  test -f "$BUILT" || { printf 'no built candidate at %s\n' "$BUILT" >&2; exit 2; }
  MOUNT=${MOUNT:-/tmp/opencode/graft-verify-$$}
  DOFF=$(python3 "$RIG/partition-offset.py" "$IMAGE") || exit 2
  sudo mkdir -p "$MOUNT"
  ATTACHED=""
  release() {
    [ -n "$ATTACHED" ] || return 0
    ATTACHED=""
    sudo umount "$MOUNT" 2>/dev/null || true
    sudo rmdir "$MOUNT" 2>/dev/null || true
  }
  trap release EXIT
  if ! sudo mount -o ro,loop,offset="$DOFF" "$IMAGE" "$MOUNT"; then
    printf 'the image has no mountable first partition at byte %s: %s\n' "$DOFF" "$IMAGE" >&2
    exit 2
  fi
  ATTACHED=1
  ARGS=(--verify-mounted --built "$BUILT" --mount "$MOUNT" --record "$RECORD")
  [ -n "$ROLLBACK" ] && ARGS+=(--rollback "$ROLLBACK")
  python3 "$RIG/graft_deploy.py" "${ARGS[@]}"
  exit $?
fi

exec python3 "$RIG/graft_deploy.py" "$@"
