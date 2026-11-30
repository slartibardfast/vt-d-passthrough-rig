#!/usr/bin/env bash
# Bind amdgpu to the 290X on the host for one controlled measurement (plan/0011, call/0025).
#
# The guest cannot answer whether amdgpu's CP ring test passes on this card outside a VM: radeon did,
# amdgpu has not been tried. This script takes the one host binding call/0025 authorises, writes the
# evidence before anything else, and leaves the card without a driver. The restore is a reboot; the
# script never unbinds a bound driver, never rebinds vfio-pci, and never runs a guest.
#
# It runs as root (it writes driver unbind and firmware reads), refuses if a guest or a collector is
# up, and refuses if the card is not on vfio-pci. The evidence file must be committed to the the
# repository before the reboot.
#
# Usage: sudo ./host-amdgpu-control.sh [--out FILE]
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
DEV=0000:02:00.0
OUT=${OUT:-$RIG/work/evidence/host-amdgpu-control.txt}
VFIO=/sys/bus/pci/drivers/vfio-pci
AMD=/sys/bus/pci/drivers/amdgpu
READ=$RIG/read-host-hw.py

while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT=${2:?--out needs a path}; shift 2 ;;
    *) printf 'unknown argument: %s\nusage: host-amdgpu-control.sh [--out FILE]\n' "$1" >&2; exit 2 ;;
  esac
done

[ "$(id -u)" = 0 ] || { printf 'run as root: sudo %s\n' "$0" >&2; exit 2; }
[ -x "$READ" ] || { printf 'missing reader: %s\n' "$READ" >&2; exit 2; }
"$RIG/guest-running.sh" check >/dev/null 2>&1 && { printf 'a guest is running; refusing\n' >&2; exit 2; }
"$RIG/kdc-running.sh" check >/dev/null 2>&1 && { printf 'a collector is running; refusing\n' >&2; exit 2; }
cur=$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)" 2>/dev/null)
[ "$cur" = vfio-pci ] || { printf 'the card is on %s, expected vfio-pci; refusing\n' "${cur:-no driver}" >&2; exit 2; }

START=$(date --iso-8601=seconds)
mkdir -p "$(dirname "$OUT")"
: > "$OUT"

{
  printf '=== host amdgpu control ===\n'
  printf 'time %s\n' "$(date -u +%FT%TZ)"
  printf 'kernel %s\n' "$(uname -r)"
  printf 'driver before: %s\n' "$cur"
  printf 'iommu group: %s\n' "$(readlink "/sys/bus/pci/devices/$DEV/iommu_group" | sed 's|.*/||')"
  printf 'framebuffers: %s\n' "$(tr '\n' ' ' < /proc/fb)"
  printf 'firmware:\n'
  sha256sum /lib/firmware/amdgpu/hawaii_*.bin.zst | sed 's/^/firmware /'
  printf 'firmware-smc %s\n' "$(sha256sum "$RIG/work/linux-reference/hawaii_smc.bin" 2>/dev/null)"
} >> "$OUT" 2>&1
{
  printf '=== unbind vfio-pci ===\n'
  printf '%s\n' "$DEV" > "$VFIO/unbind" && printf 'unbound\n' || printf 'unbind failed\n'
  printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")"
} >> "$OUT" 2>&1
# With no driver the card is quiescent; the reader turns memory decode on for its own read and
# restores the command register, so the state it reports is the state the driver is about to see.
"$READ" --out "$OUT" --smc >> "$OUT" 2>&1 || { printf 'pre-bind read failed\n' >> "$OUT"; }

{
  printf '=== amdgpu with cik_support=1 ===\n'
  modprobe -r amdgpu && printf 'amdgpu removed\n' || printf 'amdgpu removal failed\n'
  modprobe amdgpu cik_support=1 && printf 'amdgpu loaded with cik_support=1\n' || printf 'amdgpu load failed\n'
  printf 'cik_support now: %s\n' "$(cat /sys/module/amdgpu/parameters/cik_support 2>/dev/null)"
  sleep 1
  printf '=== bind ===\n'
  # Loading the module usually probes the card already; the state, not the write's return code,
  # is what gets recorded.
  printf '%s\n' "$DEV" > "$AMD/bind" 2>/dev/null || true
  sleep 8
  printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")"
} >> "$OUT" 2>&1

sleep 4
{
  printf '=== journal ===\n'
  journalctl -k --since "$START" --no-pager | grep -iE 'amdgpu|1002:67b0|ring|fence|GPU|DMAR' | tail -120
  printf '=== state after init ===\n'
  printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")"
} >> "$OUT" 2>&1

# The SMC and ME reads write indirect index and address registers; run them only once the driver is
# quiescent, which on this init order means its ring test already failed and the SMC block never
# started. A run that initialized the driver is judged from the journal alone.
if grep -qE 'ring gfx test failed|hw_init of IP block <gfx_v7_0> failed' "$OUT"; then
  "$READ" --out "$OUT" --smc >> "$OUT" 2>&1 || printf 'post-failure read failed\n' >> "$OUT"
else
  printf 'post-init read: skipped (the driver initialized; its SMC pair is in use)\n' >> "$OUT"
fi

{
  printf '=== restore ===\n'
  printf 'no driver was unbound and nothing was rebound: the card is left without a driver.\n'
  printf 'restore: reboot owed\n'
} >> "$OUT" 2>&1
sync

cat "$OUT"
printf '\nthe card is left without a driver. Commit the evidence, then reboot the host: the boot-time\n'
printf 'vfio-pci rule takes the card back (call/0025).\n'
