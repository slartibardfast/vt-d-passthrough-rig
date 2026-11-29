#!/usr/bin/env bash
# Build the Linux reference guest's initramfs (plan/0009#linux-reference-vm).
#
# Two archives, concatenated: mkinitcpio's image (modules, firmware, busybox, modprobe) and a
# tiny second one holding only /init. The kernel unpacks concatenated archives in order and a
# later file replaces an earlier one, so the reference's /init replaces the base hook's. The
# output goes under work/ and never touches /boot (call/0019 gates the boot artifacts). The
# manifest the launcher checks is rewritten here: kernel version, and the digests of the kernel,
# the initramfs, the card's ROM and every Hawaii firmware file.
set -euo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
REF=$RIG/linux-reference
OUT=${OUT:-$RIG/work/linux-reference}
KERNEL=${REF_KERNEL:-/boot/vmlinuz-linux-zen}

[ -f "$KERNEL" ] || { echo "missing kernel: $KERNEL" >&2; exit 1; }
ver=$(file "$KERNEL" | sed -E 's/.*version ([^ ]+).*/\1/')
[ -d "/usr/lib/modules/$ver" ] || { echo "no module tree for kernel $ver" >&2; exit 1; }
mkdir -p "$OUT"
echo "kernel $ver"

mkinitcpio -c "$REF/mkinitcpio.conf" -k "$ver" -g "$OUT/base.img"

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp "$REF/init" "$stage/init"
chmod 755 "$stage/init"
( cd "$stage" && echo init | cpio -o -H newc --quiet ) > "$OUT/init.cpio"
cat "$OUT/base.img" "$OUT/init.cpio" > "$OUT/initramfs-radeon.img"

{
  echo "kernel $ver"
  sha256sum "$KERNEL" "$OUT/initramfs-radeon.img" "$RIG/290x-vbios.rom" /usr/lib/firmware/radeon/hawaii_*.bin.zst
} > "$REF/manifest.txt"
cat "$REF/manifest.txt"
