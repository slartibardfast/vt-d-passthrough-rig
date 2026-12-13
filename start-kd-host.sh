#!/usr/bin/env bash
# The debug arm's Wine-side KD host (plan/0012's launch path): ptyrelay.py holds a stable
# COM1, and Wine's dosdevices/com1 must name it, because kd.exe opens COM1 once and a
# changed pts breaks the mapping mid-boot (the measured reason this script exists).
#
# The relay is the client of the run's KD socket; a collector or a stale relay running
# beside it would race or hold the mapping, so both are refused before anything starts.
set -euo pipefail

RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
LOGDIR=${LOGDIR:-/tmp/opencode}
SOCK=${KD_SOCK:-/tmp/opencode/kd.sock}
LINK=${KD_LINK:-/tmp/com1}
KDPREFIX=${WINEPREFIX:-$RIG/wineprefix}
KDIN=${KDIN:-/tmp/opencode/kdin}

if "$RIG/kdc-running.sh" check >/dev/null; then
  printf 'a kdc.py collector is already running; it would race the relay for the KD socket\n'
  printf 'stop it first: %s/kdc-running.sh stop\n' "$RIG"
  exit 2
fi
if pgrep -f "$RIG/ptyrelay.py" >/dev/null; then
  printf 'a ptyrelay.py of an earlier session is running; stop it first (a stale relay\n'
  printf 'holds the old COM1 pair, and kd.exe would open a changed pts mid-boot)\n'
  exit 2
fi
if pgrep -f "$RIG/kdrun.sh" >/dev/null; then
  printf 'a kd.exe host of an earlier session is running; stop it first (two hosts on one\n'
  printf 'COM1 would both answer the target)\n'
  exit 2
fi

rm -f "$LINK"
setsid nohup env KD_SOCK="$SOCK" KD_LINK="$LINK" python3 "$RIG/ptyrelay.py" \
  >"$LOGDIR/kd-relay.log" 2>&1 < /dev/null &
printf 'relay pid %s\n' "$!"
sleep 1

ln -sfn "$LINK" "$KDPREFIX"/dosdevices/com1
printf 'com1: %s -> %s\n' "$KDPREFIX/dosdevices/com1" "$(readlink "$KDPREFIX"/dosdevices/com1)"

rm -f "$KDIN"
mkfifo "$KDIN"
printf 'kdin fifo %s\n' "$KDIN"
KDIN=${KDIN:-/tmp/opencode/kdin}
KDOUT=${KDOUT:-$LOGDIR/kd-out.log}

# kd.exe connects when the guest exists; its handshake waits in the pty buffer until then
# and is re-sent until acknowledged, so the host starts detached like the launcher does.
# KD_B=1 rides through to kd.exe's own -b (break on connect).
setsid nohup env WINEPREFIX="$KDPREFIX" KDIN="$KDIN" KDOUT="$KDOUT" KD_B="${KD_B:-}" \
  "$RIG/kdrun.sh" >"$LOGDIR/kdrun-detached.log" 2>&1 < /dev/null &
printf 'kd pid %s\n' "$!"
printf 'logs: %s/kd-relay.log %s/kdrun-detached.log %s\n' "$LOGDIR" "$LOGDIR" "$KDOUT"
