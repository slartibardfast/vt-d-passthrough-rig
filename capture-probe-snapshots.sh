#!/usr/bin/env bash
# Sample the GART while the driver initialises (plan/0010#iommu-fault-decode).
#
# The driver unbinds every GART entry on the probe-failure path, and the unbind writes the dummy page
# with zero flags: the hold-time table is that fill (measured 2026-11-30). The bindings therefore exist
# only between the GART's enable and the teardown. The driver prints the enable line on the console, so
# the host watches the serial log and copies the table as soon as that line appears, several times in a
# row, then takes the hold state and this boot's journal lines. check-iommu-faults.py matches each
# rejected DMA address against every sample.
#
# Usage: capture-probe-snapshots.sh [--driver NAME] [--evidence FILE] [--hold SECONDS] [--samples N] [--gap S]
set -uo pipefail
cd "$(dirname "$0")"
DRIVER=amdgpu
EV=work/evidence/iommu-probe-snapshots.txt
HOLD=150
N=8
GAP=0.10
while [ $# -gt 0 ]; do
  case "$1" in
    --driver) DRIVER=$2; shift 2;;
    --evidence) EV=$2; shift 2;;
    --hold) HOLD=$2; shift 2;;
    --samples) N=$2; shift 2;;
    --gap) GAP=$2; shift 2;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2;;
  esac
done
./guest-running.sh check >/dev/null 2>&1 && { printf 'guest up; refusing\n' >&2; exit 2; }
./kdc-running.sh check >/dev/null 2>&1 && { printf 'collector up; refusing\n' >&2; exit 2; }
mkdir -p "$(dirname "$EV")"
LOG=$(mktemp /tmp/opencode/probe-snapshots.XXXXXX)
START=$(date '+%Y-%m-%d %H:%M:%S')
./run-linux-reference.sh --driver "$DRIVER" --hold "$HOLD" > "$LOG" 2>&1 &
launcher=$!
sleep 3
RUN=$(grep -oE 'run directory: .*' "$LOG" | cut -d' ' -f3)
[ -n "$RUN" ] || { printf 'no run directory\n' >&2; kill "$launcher" 2>/dev/null; exit 1; }
printf 'run: %s\n' "${RUN##*/}"
seen=0
for _ in $(seq 1 300); do
  grep -aqE 'PCIE GART.*enabled' "$RUN/serial.log" 2>/dev/null && { seen=1; break; }
  sleep 0.02
done
printf 'gart enable line on the console: %s\n' "$seen"
snaps=()
if [ "$seen" = 1 ]; then
  for k in $(seq 1 "$N"); do
    T="$RUN/probe-$k.txt"
    B="$RUN/probe-$k.gart.bin"
    python3 read-hw-state.py --out "$T" --ministate --gart-file "$B" > /dev/null 2>&1 || true
    snaps+=("$T $B")
    sleep "$GAP"
  done
fi
python3 read-hw-state.py --out "$RUN/hold.txt" --samples 1 --dma --gart-file "$RUN/hold.gart.bin" > /dev/null 2>&1 || true
wait "$launcher"
printf 'launcher exit=%s\n' "$?"
END=$(date '+%Y-%m-%d %H:%M:%S')
{
  printf 'run %s driver %s\nwindow %s | %s\n' "${RUN##*/}" "$DRIVER" "$START" "$END"
  k=0
  for pair in "${snaps[@]}"; do
    k=$((k + 1))
    printf 'snapshot %d %s\n' "$k" "$pair"
  done
  printf 'hold %s %s\n' "$RUN/hold.txt" "$RUN/hold.gart.bin"
  journalctl -k --no-pager --since "$START" --until "$END" 2>/dev/null \
    | grep -E '02:00\.[01]' | grep -E 'DMAR|resetting|reset done' | sed 's/^/journal /'
} > "$EV"
printf 'snapshots taken: %s\n' "${#snaps[@]}"
./check-iommu-faults.py "$EV"
