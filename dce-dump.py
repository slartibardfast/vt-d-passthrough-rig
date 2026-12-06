#!/usr/bin/env python3
"""Read-only dump of the 290X display (DCE) block from the host, after a guest is gone.

The scanout survives a guest's exit: the display engine keeps clocking the last
programmed surface, so its registers still name what the driver set. This reads
them through BAR 5 (the 256 KiB register aperture, sysfs resource5) the way
hawaii_cfg_reset.py reads the SMC block. The only act taken on the card is the
memory-decode bit in the command register, the same act the probe performs to
read MMIO at all; it is restored before exit. No reset, no write to any
display register.

Windows dumped (both CRTC layouts, evergreen 0x61xx and DCE8 0x6axx, plus the
MC block at 0x50xx):
  0x5000-0x51FF, 0x6000-0x61FF, 0x6a00-0x6B7F

Usage: sudo python3 dce-dump.py --out work/evidence/dce-dump-<ts>.txt
"""
import argparse
import ctypes
import mmap
import os

BDF = "0000:02:00.0"
RESOURCE = f"/sys/bus/pci/devices/{BDF}/resource5"
WINDOWS = [(0x5000, 0x200), (0x6000, 0x200), (0x6A00, 0x180)]

NAMES = {
    0x6110: "GRPH_PRIMARY_SURFACE_ADDRESS (evergreen layout)",
    0x6114: "GRPH_SECONDARY_SURFACE_ADDRESS (evergreen layout)",
    0x6118: "GRPH_CONTROL (evergreen layout)",
    0x60BC: "GRPH_ENABLE? (evergreen layout)",
    0x6A04: "GRPH_PRIMARY_SURFACE_ADDRESS (DCE8 layout)",
    0x6A08: "GRPH_SECONDARY_SURFACE_ADDRESS? (DCE8 layout)",
    0x6A0C: "GRPH_CONTROL? (DCE8 layout)",
    0x6A70: "CRTC_STATUS? (DCE8 layout)",
}


def cmd_reg():
    with open(f"/sys/bus/pci/devices/{BDF}/config", "rb") as f:
        return int.from_bytes(f.read(6)[4:6], "little")


def set_cmd(value):
    with open(f"/sys/bus/pci/devices/{BDF}/config", "wb") as f:
        f.seek(4)
        f.write(value.to_bytes(2, "little"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    saved = cmd_reg()
    print(f"command register on entry: 0x{saved:04x}")
    if not saved & 0x2:
        set_cmd(saved | 0x2)
        print("memory decode enabled for the read; restored on exit")

    try:
        size = os.path.getsize(RESOURCE)
        fd = os.open(RESOURCE, os.O_RDWR | os.O_SYNC)
        mm = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        with open(a.out, "w") as out:
            print(f"BAR5 aperture: {size} bytes", file=out)
            for base, span in WINDOWS:
                print(f"\n--- window 0x{base:04x}-0x{base + span:04x} ---", file=out)
                for off in range(base, base + span, 4):
                    val = ctypes.c_uint32.from_buffer(mm, off).value
                    name = NAMES.get(off, "")
                    if val != 0 or name:
                        print(f"0x{off:04x}: 0x{val:08x}  {name}", file=out)
        mm.close()
        os.close(fd)
    finally:
        now = cmd_reg()
        if now != saved:
            set_cmd(saved)
            print(f"command register restored: 0x{saved:04x} (was 0x{now:04x})")
    print(f"written: {a.out}")


if __name__ == "__main__":
    main()
