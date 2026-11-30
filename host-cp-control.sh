#!/usr/bin/env bash
# Bind radeon to the 290X on the host for one measurement, then restore vfio-pci.
#
# plan/0009#host-cp-control. The reference guest fails its CP ring test inside the VM; this asks
# whether the card's CP works on this machine at all outside it. The host's radeon has never
# touched the card (vfio-pci claims it at boot), so the test binds it, reads the ring test from
# the journal, and puts the card back on vfio-pci. The restore runs from a trap, so it happens
# even when the probe fails or the bind is refused.
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
DEV=0000:02:00.0
OUT=${OUT:-$RIG/work/evidence/host-cp-control.txt}
VFIO=/sys/bus/pci/drivers/vfio-pci
RAD=/sys/bus/pci/drivers/radeon

[ -d "$VFIO" ] && [ -d "$RAD" ] || { printf 'missing driver directories\n' >&2; exit 2; }
if "$RIG/guest-running.sh" check >/dev/null 2>&1; then
  printf 'a guest is running; refusing\n' >&2; exit 2
fi
cur=$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)" 2>/dev/null)
[ "$cur" = vfio-pci ] || { printf 'the card is on %s, expected vfio-pci; refusing\n' "${cur:-no driver}" >&2; exit 2; }

mkdir -p "$(dirname "$OUT")"
: > "$OUT"

restore() {
  {
    printf '=== restore ===\n'
    printf '%s unbinding radeon\n' "$(date -u +%FT%TZ)"
    printf '%s\n' "$DEV" > "$RAD/unbind" 2>/dev/null || true
    for _ in 1 2 3; do modprobe -r radeon 2>&1 | sed 's/^/modprobe -r: /'; sleep 1; done
    modprobe radeon 2>&1 | sed 's/^/modprobe: /'
    printf 'cik_support after restore: %s\n' "$(cat /sys/module/radeon/parameters/cik_support 2>/dev/null)"
    printf '%s\n' "$DEV" > "$VFIO/bind" 2>&1 | sed 's/^/vfio bind: /'
    printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")"
    printf 'iommu group: %s\n' "$(readlink "/sys/bus/pci/devices/$DEV/iommu_group" | sed 's|.*/||')"
  } >> "$OUT" 2>&1
}
trap restore EXIT

{
  printf '=== host control of the 290X CP ===\n'
  printf 'time %s\n' "$(date -u +%FT%TZ)"
  printf 'kernel %s\n' "$(uname -r)"
  printf 'driver before: %s\n' "$cur"
  printf 'driver_override: %s\n' "$(cat "/sys/bus/pci/devices/$DEV/driver_override" 2>/dev/null)"
  printf '=== unbind vfio-pci ===\n'
  printf '%s\n' "$DEV" > "$VFIO/unbind" && printf 'unbound\n' || printf 'unbind failed\n'
  printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")"
  printf '=== radeon with cik_support=1 ===\n'
  modprobe -r radeon && printf 'radeon removed\n' || printf 'radeon removal failed\n'
  modprobe radeon cik_support=1 && printf 'radeon loaded with cik_support=1\n' || printf 'radeon load failed\n'
  printf 'cik_support now: %s\n' "$(cat /sys/module/radeon/parameters/cik_support 2>/dev/null)"
  sleep 1
  printf '=== bind ===\n'
  # The sysfs write can return EBUSY after the probe has already bound the device, so the
  # state, not the return code, is what gets recorded here.
  printf '%s\n' "$DEV" > "$RAD/bind" 2>/dev/null || true
  sleep 2
  printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")" 
} >> "$OUT" 2>&1
sleep 6
{
  printf '=== journal ===\n'
  journalctl -k --since '-2 min' --no-pager | grep -iE 'radeon|1002:67b0|ring|fence|GPU' | tail -80
  printf 'driver now: %s\n' "$(basename "$(readlink "/sys/bus/pci/devices/$DEV/driver" 2>/dev/null)")"
} >> "$OUT" 2>&1
cat "$OUT"
