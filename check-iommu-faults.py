#!/usr/bin/env python3
"""Name every GPU DMA the host IOMMU rejected in one boot of the Linux reference.

The evidence is capture-probe-snapshots.sh's or capture-iommu-faults.sh's. Both carry this boot's
journal lines (`journal ...`) and one or more GART samples. A sample is either inline (`target` and
`gart` lines in the evidence) or a pair of files named by a `snapshot K TXT BIN` or `hold TXT BIN`
line: TXT is a read-hw-state.py transcript (its `target` and `VM_CONTEXT0_*` lines place and name the
table), BIN is a `pmemsave` copy of the table. Each journal fault address is matched, page by page,
to a target the registers name, else to an unnamed entry, else declared: no sample mapped that
system page.

The driver unbinds every entry at probe failure, so the hold sample is the dummy fill; the probe
samples are the ones that can name a fault (measured 2026-11-30).

Verdicts:
- named: every fault has an owner, or the boot logged none.
- declared: at least one fault is unmapped. The count is stated; the judge never calls it clean.
- FAIL: the evidence lacks its journal window or any usable GART sample.

Usage: check-iommu-faults.py EVIDENCE
"""
import re
import struct
import sys

JOURNAL = re.compile(r"fault addr 0x([0-9a-f]+) \[fault reason 0x([0-9a-f]+)\]")
DIR = re.compile(r"\[DMA (Read|Write)")
TARGET = re.compile(r"^target (\S+) gpu=0x([0-9A-F]+) size=0x([0-9A-F]+)$")
GART = re.compile(r"^gart 0x([0-9a-f]+) ([0-9a-f]{8}) ([0-9a-f]{8})$", re.I)
REG = re.compile(r"^reg (\S+) 0x[0-9A-Fa-f]{4} 0x([0-9A-Fa-f]{8})$")
PTE_ADDR = 0x000FFFFFFFFFF000


def targets_from_lines(lines):
    out = []
    for line in lines:
        m = TARGET.match(line)
        if m:
            out.append((m.group(1), int(m.group(2), 16), int(m.group(3), 16)))
    return out


def start_from_lines(lines):
    for line in lines:
        m = REG.match(line)
        if m and m.group(1) == "VM_CONTEXT0_PAGE_TABLE_START_ADDR":
            return int(m.group(2), 16)
    return None


def gart_from_lines(lines):
    out = {}
    for line in lines:
        m = GART.match(line)
        if m:
            out[(int(m.group(2), 16) << 32 | int(m.group(3), 16)) & ~0xFFF] = int(m.group(1), 16)
    return out


def gart_from_dump(path, start):
    if start is None:
        return None
    data = open(path, "rb").read()
    out = {}
    for e in range(len(data) // 8):
        lo, hi = struct.unpack_from("<II", data, e * 8)
        if lo & 3 == 3:
            out[((hi << 32) | lo) & PTE_ADDR] = start + e
    return out


def files_from(path):
    return open(path, encoding="utf-8", errors="replace").read().splitlines()


def parse(path):
    lines = files_from(path)
    faults, journal, samples = [], 0, []
    inline = [l for l in lines if l.startswith(("target ", "gart ", "reg "))]
    if any(l.startswith(("target ", "gart ")) for l in inline):
        has_gart = any(l.startswith("gart ") for l in inline)
        g = gart_from_lines(inline) if has_gart else None
        samples.append(("inline", targets_from_lines(inline), g, len(g) if g is not None else 0,
                        None if has_gart else "no gart lines in the evidence"))
    run = "run unknown"
    for line in lines:
        if line.startswith("run "):
            run = line
        if line.startswith("journal "):
            journal += 1
            m = JOURNAL.search(line)
            if m:
                d = DIR.search(line)
                faults.append((int(m.group(1), 16), int(m.group(2), 16), d.group(1) if d else "?"))
        words_ = line.split()
        if words_ == ["sample"]:
            continue          # check-linux-reference.py's own sample marker, not a sample directive
        if words_ and words_[0] in ("sample", "snapshot", "hold"):
            rest = words_[1:]
            label = words_[0]
            if rest and rest[0].isdigit():
                label = "%s %s" % (label, rest[0])
                rest = rest[1:]
            elif rest:
                label = rest[0]
                rest = rest[1:]
            txt = rest[0] if rest else None
            binp = rest[1] if len(rest) > 1 else None
            if not txt:
                samples.append((label, [], None, 0, "the sample names no transcript"))
                continue
            try:
                slines = files_from(txt)
            except OSError as e:
                samples.append((label, [], None, 0, "cannot read %s: %s" % (txt, e)))
                continue
            tg = targets_from_lines(slines)
            if binp:
                start = start_from_lines(slines)
                try:
                    g = gart_from_dump(binp, start)
                    problem = None if g is not None else "no VM_CONTEXT0_PAGE_TABLE_START_ADDR in %s" % txt
                except OSError as e:
                    g, problem = None, "cannot read %s: %s" % (binp, e)
            else:
                has = any(l.startswith("gart ") for l in slines)
                g = gart_from_lines(slines) if has else None
                problem = None if has else "no gart lines in %s" % txt
            samples.append((label, tg, g, len(g) if g is not None else 0, problem))
    return run, faults, journal, samples


def owner(gpu_page, targets):
    gpu = gpu_page << 12
    for name, base, size in targets:
        if gpu >> 12 == base >> 12 or (size and base <= gpu < base + size):
            return name
    return None


def main(argv):
    if len(argv) != 2:
        print("usage: check-iommu-faults.py EVIDENCE")
        return 2
    run, faults, journal, samples = parse(argv[1])
    if not journal:
        print("FAIL no journal window in the evidence; nothing can be matched")
        return 1
    usable = [s for s in samples if s[2] is not None]
    print(run)
    for label, tg, g, n, problem in samples:
        print("sample %-10s targets %d, GART entries %d%s" % (
            label, len(tg), n, "" if not problem else " (%s)" % problem))
    fallback = next((s[1] for s in samples if s[1]), [])
    if not fallback:
        print("FAIL no sample carries the registers that name a target")
        return 1
    if not usable:
        print("FAIL no sample carries a readable GART table")
        return 1
    unmapped = 0
    for addr, reason, direction in faults:
        named = None
        for label, tg, g, _, _ in usable:
            page = g.get(addr & ~0xFFF)
            if page is not None:
                named = "%s (gpu page 0x%X, %s)" % (owner(page, tg or fallback) or "gtt entry, no named target", page, label)
                break
        if named is None:
            unmapped += 1
            named = "UNMAPPED, no sample names this system page"
        print("fault %-5s 0x%08X reason 0x%02X: %s" % (direction, addr, reason, named))
    if not faults:
        print("outcome: named. This boot logged no IOMMU fault for the device.")
        return 0
    print("outcome: %s. %d fault(s): %d mapped, %d unmapped." % (
        "declared" if unmapped else "named", len(faults), len(faults) - unmapped, unmapped))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
