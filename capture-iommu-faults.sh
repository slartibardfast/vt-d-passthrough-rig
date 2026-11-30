#!/usr/bin/env bash
# Boot the Linux reference once and name every GPU DMA the host IOMMU rejects
# (plan/0010#iommu-fault-decode).
#
# The reference guest holds with the driver loaded. At the hold the host reads the registers that
# name the GPU's DMA targets and, through BAR 0, every GART entry context 0 maps; after the machine
# quits this boot's journal lines are appended, taken from the window that opens before QEMU starts
# and closes after it exits. check-iommu-faults.py then matches each faulting address to a target, a
# GART entry, or declares it unmapped.
#
# Usage: capture-iommu-faults.sh [--driver amdgpu|radeon] [--evidence FILE] [--hold SECONDS]
set -uo pipefail
cd "$(dirname "$0")"
DRIVER=amdgpu
EV=work/evidence/iommu-faults.txt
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
LOG=$(mktemp /tmp/opencode/iommu-faults-launch.XXXXXX)
START=$(date '+%Y-%m-%d %H:%M:%S')
./run-linux-reference.sh --driver "$DRIVER" --hold "$HOLD" > "$LOG" 2>&1 &
launcher=$!
sleep 3
RUN=$(grep -oE 'run directory: .*' "$LOG" | cut -d' ' -f3)
[ -n "$RUN" ] || { printf 'no run directory\n' >&2; kill "$launcher" 2>/dev/null; exit 1; }
printf 'run: %s\n' "${RUN##*/}"
held=0
for _ in $(seq 1 100); do
  grep -aq 'linux-reference: holding' "$RUN/serial.log" 2>/dev/null && { held=1; break; }
  sleep 2
done
printf 'guest holding: %s\n' "$held"
if [ "$held" = 1 ]; then
  python3 read-hw-state.py --out "$EV" --samples 1 --ring --dma --gart \
    --peek 0xA00000:520 --peek 0xA010C0:16 --peek 0xA00800:8 > /tmp/opencode/iommu-reader.out 2>&1
  printf 'reader exit=%s\n' "$?"
  grep -E '^(reg (VM_CONTEXT0_CNTL |VM_CONTEXT0_PAGE_TABLE_BASE_ADDR)|ring_|pte|gart |target )' "$EV" | head -12
fi
wait "$launcher"
printf 'launcher exit=%s\n' "$?"
END=$(date '+%Y-%m-%d %H:%M:%S')
{
  printf 'run %s driver %s\nwindow %s | %s\n' "${RUN##*/}" "$DRIVER" "$START" "$END"
  journalctl -k --no-pager --since "$START" --until "$END" 2>/dev/null \
    | grep -E '02:00\.[01]' | grep -E 'DMAR|resetting|reset done' | sed 's/^/journal /'
  grep -aE '^sysfs BAR5 read' "$RUN/report.txt" 2>/dev/null | sed 's/^/guest /'
} >> "$EV"
printf 'journal lines: %s   gart entries: %s\n' "$(grep -c '^journal ' "$EV")" "$(grep -c '^gart ' "$EV")"
./check-iommu-faults.py "$EV"
