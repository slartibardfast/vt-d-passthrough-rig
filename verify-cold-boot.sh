#!/usr/bin/env bash
# Verify, read-only, that the host was power-cycled and that the card presents the fresh
# state the reset-depth ladder starts from (plan/0011). Nothing here writes to the card:
# journal, boot id, setpci, lspci and sysfs reads only. The lessons of the first cold boot
# are built in. A driver binding is read with readlink, never cat on the symlink. A boot is
# called cold only when the previous boot's journal ends in System Power Off. The BARs are
# compared with the kernel's own assignment, so an unprogrammed BAR, each of which reads
# its all-ones power-on default, cannot pass for a fresh one.
#
# Usage: verify-cold-boot.sh [PREVIOUS_BOOT_ID]
#   Exit 0 when every check passes, 1 when one fails, 2 when the boot cannot be called cold.
set -uo pipefail
PREV=${1:-}
B0=/sys/bus/pci/devices/0000:02:00.0
B1=/sys/bus/pci/devices/0000:02:00.1
ok=0
bad=0
pass() { printf 'ok    %s\n' "$*"; ok=$((ok + 1)); }
fail() { printf 'FAIL  %s\n' "$*"; bad=$((bad + 1)); }
info() { printf '      %s\n' "$*"; }
cfg() { sudo setpci -s 02:00.0 "$1.l"; }
assigned() { sed -n "$1p" "$B0/resource" | awk '{print $1}'; }

echo "verify-cold-boot: $(date -u '+%F %H:%M:%SZ')"

# How the previous boot ended decides whether this one may be called cold.
prev_tail=$(sudo journalctl -b -1 -n 40 --no-pager 2>/dev/null)
prev_end=$(printf '%s\n' "$prev_tail" | grep -m1 -E 'Reached target (System Power Off|Reboot|Reboot.*)' | cut -c1-15)
if printf '%s\n' "$prev_tail" | grep -q 'Reached target System Power Off'; then
  pass "the previous boot ended in System Power Off at $prev_end"
elif printf '%s\n' "$prev_tail" | grep -qE 'Reached target Reboot|Rebooting'; then
  fail "the previous boot ended in a reboot at $prev_end: a warm boot, and the card kept its power"
  echo "verdict: WARM, $bad failed"
  exit 2
else
  pass "the previous boot's journal ends abruptly at $(printf '%s\n' "$prev_tail" | tail -1 | cut -c1-15): power was cut while running (cold, not clean)"
fi
boot_id=$(cat /proc/sys/kernel/random/boot_id)
if [ -n "$PREV" ]; then
  case "$boot_id" in
    "$PREV"*) fail "boot id ${boot_id:0:8} still carries $PREV: no boot since the recorded one" ;;
    *) pass "boot id changed: $PREV is now ${boot_id:0:8}" ;;
  esac
fi
info "boots: $(sudo journalctl --list-boots --no-pager 2>/dev/null | tail -2 | awk '{printf "%s %s %s to %s %s; ", $1, $4, $5, $8, $9}')"
info "$(systemd-analyze 2>/dev/null | head -1)"
dirty=$(sudo journalctl -b 0 --no-pager 2>/dev/null | grep -ciE 'uncleanly|is corrupted|unclean shutdown')
[ "$dirty" = 0 ] && pass "this boot's journal carries no corruption or unclean-shutdown line" \
  || fail "$dirty journal integrity line(s) in this boot"

# Identity, then the BARs against the kernel's assignment.
id0="$(sudo setpci -s 02:00.0 0.w):$(sudo setpci -s 02:00.0 2.w)"
id1="$(sudo setpci -s 02:00.1 0.w):$(sudo setpci -s 02:00.1 2.w)"
[ "$id0" = 1002:67b0 ] && pass "02:00.0 reads $id0" || fail "02:00.0 reads $id0, expected 1002:67b0"
[ "$id1" = 1002:aac8 ] && pass "02:00.1 reads $id1" || fail "02:00.1 reads $id1, expected 1002:aac8"
unprogrammed=1
for off in 0x10 0x14 0x18 0x1c 0x20 0x24 0x30; do
  v=$(cfg "$off")
  case "$v" in ffffffff|f000000c|ff80000c|ffffff01|fffc0000|fffe0001) ;; *) unprogrammed=0 ;; esac
done
[ "$unprogrammed" = 1 ] && fail "every BAR reads its all-ones power-on default: unprogrammed, the half-revived state"
check_bar() {    # check_bar <config offset> <resource line> <name> <low-bit mask to ignore>
  local want have
  want=$(printf '0x%08x' $(( $(printf '%d' "$(assigned "$2")") & 0xffffffff & ~($4) )))
  have=$(printf '0x%08x' $(( $(printf '%d' "0x$(cfg "$1")") & ~($4) )))
  [ "$want" = "$have" ] && pass "$3 at $have equals the kernel's assignment" \
    || fail "$3 reads $(cfg "$1") where the kernel assigned $want"
}
check_bar_high() {    # the upper dword of a 64-bit BAR against the resource start's bits 63 to 32
  local want have
  want=$(printf '0x%08x' $(( $(printf '%d' "$(assigned "$2")") >> 32 )))
  have=$(printf '0x%08x' $(( $(printf '%d' "0x$(cfg "$1")") )))
  [ "$want" = "$have" ] && pass "$3 at $have equals the kernel's assignment" \
    || fail "$3 reads $(cfg "$1") where the kernel assigned $want"
}
check_bar 0x10 1 "BAR0 low"  0xf
check_bar_high 0x14 1 "BAR0 high"
check_bar 0x18 3 "BAR2 low"  0xf
check_bar_high 0x1c 3 "BAR2 high"
check_bar 0x24 6 "BAR5"      0xf
check_bar 0x30 7 "ROM"       0x7ff
info "link: $(sudo lspci -vv -s 02:00.0 2>/dev/null | grep -m1 LnkSta | tr -s '\t ' ' ')"

# Nothing running, nothing holding the device, no guest yet in this boot.
q=$(pgrep -x qemu-system-x86 | wc -l)
h=$(sudo fuser /dev/vfio/17 2>/dev/null | wc -w)
c=$(sudo fuser /dev/vfio/devices/* 2>/dev/null | wc -w)
[ "$q" = 0 ] && [ "$h" = 0 ] && [ "$c" = 0 ] && pass "no QEMU, no holder of the group node or the cdevs" \
  || fail "qemu processes $q, group holders $h, cdev holders $c"
opens=$(sudo journalctl -k -b --no-pager 2>/dev/null | grep -c 'vfio-pci 0000:02:00.0: enabling device')
[ "$opens" = 0 ] && pass "no device open in this boot's journal: no guest has run" \
  || fail "$opens device open(s) in this boot's journal: a guest has run since the boot"

# What the protections rung will start from (reported, not judged).
info "02:00.0: driver $(basename "$(readlink "$B0/driver" 2>/dev/null || echo none)"), reset_method '$(cat "$B0/reset_method" 2>/dev/null)', power $(cat "$B0/power_state")"
info "02:00.1: driver $(basename "$(readlink "$B1/driver" 2>/dev/null || echo none)"), driver_override '$(cat "$B1/driver_override" 2>/dev/null)', reset_method file $([ -e "$B1/reset_method" ] && echo present || echo absent)"
info "thp: $(cat /sys/kernel/mm/transparent_hugepage/enabled)"

echo "verdict: $ok passed, $bad failed"
[ "$bad" = 0 ]
