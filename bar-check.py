#!/usr/bin/env python3
"""Check a device's BAR registers against the kernel's resource map, and put them back if they disagree.

The address-decode fault of 2026-12-05 was a card whose BAR registers had lost the values the kernel assigned:
both 64-bit high dwords and BAR5 itself, while the rest of the configuration was intact. Every read to the
unclaimed region was then rejected as an unsupported request, and the card looked dead. The fix was to rewrite
the registers from the kernel's resource map with decode off, then turn decode back on.

This is that check, as a first step: read the registers, compare them against the map the kernel recorded, and
restore on a mismatch. It is read-only unless a mismatch is found, and it reports what it saw either way.

Usage: bar-check.py [--bdf 0000:02:00.0] [--dry-run] [--out FILE]
"""
import argparse
import json
import os
import struct
import sys

# The standard header's BARs and the ROM BAR, in the order the resource file lists their ranges.
FIELDS = [("BAR0", 0x10, 0, True), ("BAR2", 0x18, 2, True), ("BAR4", 0x20, 4, False),
          ("BAR5", 0x24, 5, False), ("ROM", 0x30, 6, False)]
COMMAND = 0x04
MEMORY_DECODE = 0x0002


def read_config(dev, n=64):
    fd = os.open(os.path.join(dev, "config"), os.O_RDWR)
    try:
        return os.pread(fd, n, 0), fd
    except Exception:
        os.close(fd)
        raise


def resource_map(dev):
    path = os.path.join(dev, "resource")
    if not os.path.exists(path):
        return None
    out = []
    for line in open(path):
        parts = line.split()
        if len(parts) == 3:
            out.append((int(parts[0], 16), int(parts[1], 16)))
    return out


def want_value(cfg, off, line, is_64):
    """The register value the kernel's map implies, keeping the type bits the register already carries."""
    lo = line[0]
    cur = struct.unpack_from("<I", cfg, off)[0]
    flags = cur & 0xF if is_64 else cur & 0x1
    low = (lo & 0xFFFFFFFF & ~0xF) | flags if is_64 else (lo & 0xFFFFFFF0) | flags
    high = (lo >> 32) & 0xFFFFFFFF if is_64 else None
    return low, high


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bdf", default="0000:02:00.0")
    ap.add_argument("--sysfs-root", default="/", help="the root above sys/, so the check can run on a fake tree")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    dev = os.path.join(a.sysfs_root, "sys/bus/pci/devices", a.bdf)
    if not os.path.isdir(dev):
        print("no such device: %s" % dev)
        return 2
    rmap = resource_map(dev)
    if rmap is None:
        rep = {"bdf": a.bdf, "checked": False, "reason": "the device has no resource file"}
        if a.out:
            json.dump(rep, open(a.out, "w"))
        print("bar-check: no resource map, nothing compared")
        return 0

    cfg, fd = read_config(dev)
    before, plan = {}, []
    for name, off, idx, is64 in FIELDS:
        if idx >= len(rmap) or (rmap[idx][0] == 0 and rmap[idx][1] == 0):
            before[name] = {"register": None, "map": None, "agrees": None}
            continue
        lo, hi = want_value(cfg, off, rmap[idx], is64)
        cur = struct.unpack_from("<I", cfg, off)[0]
        ok = cur == lo and (hi is None or struct.unpack_from("<I", cfg, off + 4)[0] == hi)
        before[name] = {"register": "0x%08x" % cur, "map": "0x%08x" % lo, "agrees": ok}
        if not ok:
            plan.append((off, lo, hi))

    broken = [n for n, v in before.items() if v.get("agrees") is False]
    fixed = None
    if broken and not a.dry_run:
        os.pwrite(fd, struct.pack("<H", 0), COMMAND)          # decode off
        for off, lo, hi in plan:
            os.pwrite(fd, struct.pack("<I", lo), off)
            if hi is not None:
                os.pwrite(fd, struct.pack("<I", hi), off + 4)
        os.pwrite(fd, struct.pack("<H", MEMORY_DECODE | 0x0001), COMMAND)   # decode on
        cfg2 = os.pread(fd, 64, 0)
        fixed = all(struct.unpack_from("<I", cfg2, off)[0] == lo
                    and (hi is None or struct.unpack_from("<I", cfg2, off + 4)[0] == hi)
                    for off, lo, hi in plan)
    os.close(fd)

    rep = {"bdf": a.bdf, "checked": True, "broken": broken, "fixed": fixed,
           "restored": bool(broken) and fixed, "fields": before}
    if a.out:
        json.dump(rep, open(a.out, "w"), indent=1, sort_keys=True)
    if not broken:
        print("bar-check: the registers agree with the map")
    elif a.dry_run:
        print("bar-check: %s disagree with the map (%s), dry run" % (len(broken), ", ".join(broken)))
    else:
        print("bar-check: %s disagreed with the map (%s); restore %s"
              % (len(broken), ", ".join(broken), "verified" if fixed else "DID NOT verify"))
    return 0 if (not broken or fixed) else 1


if __name__ == "__main__":
    sys.exit(main())
