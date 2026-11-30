#!/usr/bin/env bash
# Freeze the guest at the GART's enable and read the table while the bindings are in place
# (plan/0010#iommu-fault-decode).
#
# The driver unbinds every GART entry on the probe-failure path, and the unbind writes the dummy page
# with zero flags, so the hold-time table is that fill (measured 2026-11-30). The bindings exist only
# between the GART's enable and the teardown. The console carries information lines only at loglevel
# eight on this kernel, so the launcher is asked for that, and this script watches the serial file for
# the driver's GART line (a cheap file read, unlike a monitor round-trip), sends `stop` the moment it
# appears, reads the whole table at leisure while the vCPUs are frozen, then `cont`s the guest to its
# hold and takes the hold state and this boot's journal lines.
#
# Usage: capture-probe-freeze.sh [--driver NAME] [--evidence FILE] [--hold SECONDS]
set -uo pipefail
cd "$(dirname "$0")"
DRIVER=amdgpu
EV=work/evidence/iommu-probe-freeze.txt
HOLD=150
while [ $# -gt 0 ]; do
  case "$1" in
    --driver) DRIVER=$2; shift 2;;
    --evidence) EV=$2; shift 2;;
    --hold) HOLD=$2; shift 2;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2;;
  esac
done
./guest-running.sh check >/dev/null 2>&1 && { printf 'guest up; refusing\n' >&2; exit 2; }
./kdc-running.sh check >/dev/null 2>&1 && { printf 'collector up; refusing\n' >&2; exit 2; }
mkdir -p "$(dirname "$EV")"
LOG=$(mktemp /tmp/opencode/probe-freeze.XXXXXX)
START=$(date '+%Y-%m-%d %H:%M:%S')
./run-linux-reference.sh --driver "$DRIVER" --hold "$HOLD" --verbose-console > "$LOG" 2>&1 &
launcher=$!
sleep 2
RUN=$(grep -oE 'run directory: .*' "$LOG" | cut -d' ' -f3)
[ -n "$RUN" ] || { printf 'no run directory\n' >&2; kill "$launcher" 2>/dev/null; exit 1; }
printf 'run: %s\n' "${RUN##*/}"
python3 read-hw-state.py --out "$RUN/probe-frozen.txt" \
  --freeze-on-log "$RUN/serial.log:PCIE GART.*enabled" \
  --samples 1 --dma --ring --gart --resume > "$RUN/probe-frozen.log" 2>&1
printf 'frozen read exit=%s\n' "$?"
grep -E '^(frozen|resumed|target |gart entries|gart_table)' "$RUN/probe-frozen.log" | head -10
held=0
for _ in $(seq 1 100); do
  grep -aq 'linux-reference: holding' "$RUN/serial.log" 2>/dev/null && { held=1; break; }
  sleep 2
done
printf 'guest holding: %s\n' "$held"
python3 read-hw-state.py --out "$RUN/hold.txt" --samples 1 --dma --gart > /dev/null 2>&1
wait "$launcher"
printf 'launcher exit=%s\n' "$?"
END=$(date '+%Y-%m-%d %H:%M:%S')
{
  printf 'run %s driver %s\nwindow %s | %s\n' "${RUN##*/}" "$DRIVER" "$START" "$END"
  printf 'sample frozen %s\n' "$RUN/probe-frozen.txt"
  printf 'sample hold %s\n' "$RUN/hold.txt"
  journalctl -k --no-pager --since "$START" --until "$END" 2>/dev/null \
    | grep -E '02:00\.[01]' | grep -E 'DMAR|resetting|reset done' | sed 's/^/journal /'
} > "$EV"
./check-iommu-faults.py "$EV"
