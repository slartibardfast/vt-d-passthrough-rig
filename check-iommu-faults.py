#!/usr/bin/env python3
"""Name every GPU DMA the host IOMMU rejected in one boot of the Linux reference.

The evidence file is capture-iommu-faults.sh's: the host's register sample (`dma` and `target`
lines), the GART entries the host read through BAR 0 (`gart GPU_PAGE HI LO`), and this boot's journal
lines (`journal ...`). Each journal fault address is matched, page by page, to a target the registers
name, else to an unnamed GART entry, else declared: no context-0 entry named that system page
when the report was cut.

Verdicts:
- named: every fault has an owner (a target or an unnamed GART entry), or the boot logged none.
- declared: at least one fault is unmapped. The count is stated, and the judge never calls it clean.
- FAIL: the evidence lacks its journal window or its GART entries, so nothing can be matched.

Usage: check-iommu-faults.py EVIDENCE
"""
import re
import sys

JOURNAL = re.compile(r"fault addr 0x([0-9a-f]+) \[fault reason 0x([0-9a-f]+)\]")
DIR = re.compile(r"\[DMA (Read|Write)")
TARGET = re.compile(r"^target (\S+) gpu=0x([0-9A-F]+) size=0x([0-9A-F]+)$")
GART = re.compile(r"^gart 0x([0-9a-f]+) ([0-9a-f]{8}) ([0-9a-f]{8})$")


def parse(path):
    faults, targets, gart, journal = [], [], {}, 0
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.rstrip("\n")
            if line.startswith("journal "):
                journal += 1
                m = JOURNAL.search(line)
                if m:
                    d = DIR.search(line)
                    faults.append((int(m.group(1), 16), int(m.group(2), 16), d.group(1) if d else "?"))
            elif line.startswith("target "):
                m = TARGET.match(line)
                if m:
                    targets.append((m.group(1), int(m.group(2), 16), int(m.group(3), 16)))
            elif line.startswith("gart "):
                m = GART.match(line)
                if m:
                    phys = (int(m.group(2), 16) << 32) | int(m.group(3), 16)
                    gart[phys & ~0xFFF] = int(m.group(1), 16)
    return faults, targets, gart, journal


def owner(gpu_page, targets):
    gpu = gpu_page << 12
    for name, base, size in targets:
        if gpu >> 12 == base >> 12 or (size and base <= gpu < base + size):
            return name
    return None


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1])
        return 2
    faults, targets, gart, journal = parse(argv[1])
    if not journal:
        print("FAIL no journal window in the evidence; nothing can be matched")
        return 1
    if not gart:
        print("FAIL no GART entries in the evidence; nothing can be matched")
        return 1
    for line in open(argv[1], encoding="utf-8", errors="replace"):
        if line.startswith("run "):
            print(line.rstrip("\n"))
    print("targets the registers name:")
    for name, base, size in targets:
        print("  %-22s gpu 0x%X size 0x%X" % (name, base, size))
    print("GART entries context 0 maps: %d" % len(gart))
    unmapped = 0
    for addr, reason, direction in faults:
        page = gart.get(addr & ~0xFFF)
        if page is None:
            unmapped += 1
            named = "UNMAPPED, no context-0 entry names this system page"
        else:
            named = "%s (gpu page 0x%X)" % (owner(page, targets) or "gtt entry, no named target", page)
        print("fault %-5s 0x%08X reason 0x%02X: %s" % (direction, addr, reason, named))
    if not faults:
        print("outcome: named. This boot logged no IOMMU fault for the device.")
        return 0
    print("outcome: %s. %d fault(s): %d mapped, %d unmapped." % (
        "declared" if unmapped else "named", len(faults), len(faults) - unmapped, unmapped))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
