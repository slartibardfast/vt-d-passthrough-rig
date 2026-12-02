#!/usr/bin/env bash
# Build the Linux reference guest's initramfs (plan/0009#linux-reference-vm).
#
# One archive: mkinitcpio's image (modules, firmware, busybox, modprobe) with the base hook's
# /init replaced by the reference's through replace-init.py. The output goes under work/ and
# never touches /boot (call/0019 gates the boot artifacts). The manifest the launcher checks is
# rewritten here: kernel version, and the digests of the kernel, the initramfs, the card's ROM
# and every Hawaii firmware file.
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

# The MMIO helper is built static and added under its guest name by a second replace-init pass:
# mkinitcpio keeps any FILES entry under its host path.
cc -static -O2 -Wall -Werror -o "$OUT/pci-mmio" "$REF/pci-mmio.c"
cc -static -O2 -Wall -Werror -o "$OUT/ssync-probe" "$REF/ssync-probe.c"
mkinitcpio -c "$REF/mkinitcpio.conf" -k "$ver" -g "$OUT/base.img"

# The reference's /init replaces the base hook's inside one archive. Appending a second archive
# after mkinitcpio's image was measured failing on kernel 7.3.6 ("invalid magic at start of
# compressed archive"), and mkinitcpio's image is itself an early cpio plus a zstd frame, so
# replace-init.py reads it as the kernel does and writes one uncompressed archive.
python3 "$REF/replace-init.py" "$OUT/base.img" "$REF/init" init "$OUT/pci-mmio" usr/bin/pci-mmio \
  "$OUT/ssync-probe" usr/bin/ssync-probe \
  > "$OUT/initramfs-radeon.img"

# The tactical quirk loads the SMC image from the host side: QEMU reads a plain file, so the
# system's compressed copy is decompressed beside the initramfs, and the manifest pins it next to
# the compressed copy the guest's initramfs carries (plan/0011#reset-the-card-with-the-smc-running).
zstd -dc /usr/lib/firmware/amdgpu/hawaii_smc.bin.zst > "$OUT/hawaii_smc.bin"

{
  echo "kernel $ver"
  sha256sum "$KERNEL" "$OUT/initramfs-radeon.img" "$RIG/290x-vbios.rom" "$OUT/hawaii_smc.bin" /usr/lib/firmware/radeon/hawaii_*.bin.zst
} > "$REF/manifest.txt"
cat "$REF/manifest.txt"
