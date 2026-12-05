#!/usr/bin/env python3
"""Read the same bytes over and over and say whether the answers agree. Read-only, no writes at all.

The campaign stops on a config path that reads `0xffffffff`, because that means the device is not answering.
A path that answers *differently each time* is the same class of fault with a different signature, and the
first version of the rule missed it: a row can carry a plausible vendor ID on one read and zero on the next.
This probe names the signature by measuring it: N reads of the same range, how many distinct answers came
back, which bytes move, and what each answer was.

Both paths are checked, because the distinction matters for what to believe next. If the config path varies
while the MMIO path is steady, the device is answering MMIO and the config space is the thing failing. If
both vary, it is the link.

Usage: cfg-stability.py [--bdf 0000:02:00.0] [--reads 64] [--bar resource5]
"""
import argparse
import collections
import mmap
import os
import struct
import sys

CFG_RANGE = (0x00, 0x100)          # the whole header, since a corrupt byte can sit anywhere in it
MMIO_OFFSETS = [0x00030100, 0x00030104, 0x000028C8, 0x00005428, 0x000086D8, 0x0000D20C]


def read_config(path, start, n):
    with open(path, "rb") as f:
        f.seek(start)
        return f.read(n)


def read_mmio(path, offsets):
    """Read the BAR through a read-only mmap.

    A plain `pread` of `resource5` returns EIO on this kernel, which is why the campaign's own tool maps the
    page instead. Copying that here keeps the probe able to answer the only question it is for: whether the
    same address gives the same answer twice.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        mm = mmap.mmap(fd, os.path.getsize(path), mmap.MAP_SHARED, mmap.PROT_READ)
        try:
            out = []
            for off in offsets:
                if off + 4 > len(mm):
                    out.append(None)
                    continue
                out.append(struct.unpack("<I", mm[off:off + 4])[0])
            return tuple(out)
        finally:
            mm.close()
    finally:
        os.close(fd)


def dead_all_ff(sample):
    """True when every byte of the answer is 0xff: the device is not answering, it is not busy."""
    try:
        return bytes(sample) == b"\xff" * len(sample)
    except TypeError:
        return all(v == 0xFFFFFFFF for v in sample)


def report(label, samples, show):
    counts = collections.Counter(samples)
    top, top_n = counts.most_common(1)[0]
    print("%-10s %d reads, %d distinct answer(s)" % (label, len(samples), len(counts)))
    for value, n in counts.most_common(6):
        print("   %4d x  %s" % (n, show(value)))
    if len(counts) > 1:
        moves = [i for i in range(len(top)) if any(len(v) > i and v[i] != top[i] for v in counts)]
        print("   UNSTABLE: byte index %s differs between reads"
              % ",".join(hex(i) for i in moves[:24]))
    elif dead_all_ff(top):
        # One answer, and it is all-ones: agreement here is the sound of a link with nothing on the other
        # side, so calling it stable would be the false-completion error this campaign has now met twice.
        print("   DEAD: every read returns 0xffffffff at every offset")
    else:
        print("   stable")
    return len(counts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bdf", default="0000:02:00.0")
    ap.add_argument("--reads", type=int, default=64)
    ap.add_argument("--bar", default="resource5")
    a = ap.parse_args()

    dev = "/sys/bus/pci/devices/%s" % a.bdf
    if not os.path.isdir(dev):
        print("no such device: %s" % dev)
        return 2
    start, length = CFG_RANGE
    cfg = [read_config(os.path.join(dev, "config"), start, length) for _ in range(a.reads)]
    bad = report("config", cfg, lambda v: v[:8].hex() + " " + v[8:16].hex())

    bar = os.path.join(dev, a.bar)
    mmio = None
    if os.path.exists(bar):
        try:
            mmio = [read_mmio(bar, MMIO_OFFSETS) for _ in range(a.reads)]
        except OSError as exc:
            print("%-10s unreadable: %s" % (a.bar, exc))
            mmio = None
        bad2 = report(a.bar, mmio,
                      lambda v: " ".join("none" if x is None else "%08x" % x for x in v))
    else:
        print("%-10s absent, nothing read" % a.bar)

    print("-- verdict: config %s" % ("stable" if bad == 1 else "UNSTABLE"))
    if mmio:
        print("-- verdict: %s %s" % (a.bar, "stable" if bad2 == 1 else "UNSTABLE"))
    if all(v == 0xFFFFFFFF for v in (mmio[0] if mmio else ())):
        print("-- the BAR reads 0xffffffff at every sampled offset: the device is not answering MMIO")
    return 0 if bad == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
