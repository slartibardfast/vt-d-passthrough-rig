#!/usr/bin/env bash
# Start the canonical descriptor instrument boot DETACHED from the caller's
# process group.
#
# Why this exists: a boot launched as a plain background child of a tool call
# is killed when that call is reaped (a harness timeout sends SIGTERM to the
# whole process group), so an instrument boot that took four minutes to reach
# the logon screen died mid-measurement with nothing to show for it. setsid
# puts the launcher and its QEMU in their own session, outside the caller's
# group, so the boot outlives the call that started it.
set -uo pipefail

RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

# No argument may start a machine. `--help` used to boot one: this script does its work by
# running, so a caller that probed the interface got a live guest instead of a usage line.
# That happened twice on 2026-11-15, and both guests had to be stopped mid-boot. Flags are
# refused here, before any mount, any hive and any QEMU; only a plain path is an argument.
case "${1:-}" in
  -h|--help)
    printf 'usage: %s\n' 'start-boot-detached.sh takes no arguments; WORK=<disk-image> selects the disk' >&2
    exit 0;;
esac
for arg in "$@"; do
  case "$arg" in
    -*)
      printf 'unknown argument: %s\nusage: %s\n' "$arg" 'start-boot-detached.sh takes no arguments; WORK=<disk-image> selects the disk' >&2
      exit 2;;
  esac
done
LOGDIR=${LOGDIR:-/tmp/opencode}
DISK=${WORK:-/home/dconnolly/xp64-rig/xp64-gpu.raw}

test -b "$DISK" 2>/dev/null || test -f "$DISK" || { printf 'no such disk: %s\n' "$DISK"; exit 2; }
if "$RIG/guest-running.sh" check >/dev/null; then
  printf 'a QEMU is already running; refusing to start a second one on this GPU\n'
  exit 2
fi
if "$RIG/kdc-running.sh" check >/dev/null; then
  printf 'a kdc.py collector is already running; it would race this boot for the KD socket\n'
  printf 'stop it first: %s/kdc-running.sh stop\n' "$RIG"
  exit 2
fi
rm -f "$RIG/mon.sock"
# plan/0012's launch path: KD_CLIENT=none keeps kdc.py off the run's KD socket, so the
# Wine-side kd.exe (through ptyrelay.py, started by start-kd-host.sh) owns it. The racing-
# collector refusal above is unconditioned on purpose: another client on the socket races
# this boot whichever client it serves.
if [ "${KD_CLIENT:-kdc}" != none ]; then
  setsid nohup env KD_SOCK="${KD_SOCK:-/tmp/opencode/kd.sock}" KDC_LOG="${KDC_LOG:-$RIG/kdc-live.log}" \
    KDC_MODULES="${KDC_MODULES:-$RIG/modules.txt}" \
    KDC_CATCHES="${KDC_CATCHES:-$RIG/work/captor-catches.log}" \
    python3 "$RIG/kdc.py" >"$LOGDIR/kdc-detached.log" 2>&1 < /dev/null &
  printf 'kdc pid %s\n' "$!"
  sleep 1
else
  printf 'KD_CLIENT=none: no collector starts; the run KD socket stays free for the relay\n'
fi
setsid nohup env WORK="$DISK" KD_SOCK="${KD_SOCK:-/tmp/opencode/kd.sock}" \
  SEABIOS_LOG="${SEABIOS_LOG:-/tmp/opencode/seabios.log}" \
  "$RIG/run-driver.sh" >"$LOGDIR/run-driver-detached.log" 2>&1 < /dev/null &
printf 'launcher pid %s\n' "$!"
printf 'logs: %s/run-driver-detached.log %s/kdc-detached.log\n' "$LOGDIR" "$LOGDIR"
