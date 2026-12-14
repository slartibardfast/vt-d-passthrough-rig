#!/usr/bin/env python3
"""Generate the stageE base-edits inventory (plan/0012#our-base-edits-inventoried-against-stock-pack3).

Every changed range between stock pack3 x64 and stageE, named by its containing function or
data site and attributed to the build stage that introduced it through the intermediate builds
(stageC-full, stageD). The stock and stageE hashes are asserted; an intermediate that is not
present leaves its ranges unattributed rather than guessed.
"""
import hashlib
import json
import os
import struct
import sys

STOCK = "work/rea/pack3-x64-ati2mtag.sys"
STAGE_E = "work/rea/stageE-ati2mtag.sys"
STOCK_SHA = "4ace20660e4ebbbc7d221788485396521c5b9b0ea17609438a52d60ebb90509a"
STAGE_E_SHA = "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5"
STAGE_C = os.environ.get("STAGE_C_FULL", "/home/dconnolly/xp64-rig/work/stageC-full/ati2mtag.sys")
STAGE_D = os.environ.get("STAGE_D", "/home/dconnolly/xp64-rig/work/stageD/ati2mtag-s4_fatal_fix.sys")
INVENTORY = "work/rea/sessions/stageE-vs-pack3x64.evidence.json"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def ranges(a, b, merge=64):
    out, start = [], None
    for n in range(min(len(a), len(b))):
        if a[n] != b[n]:
            if start is None:
                start = n
        else:
            if start is not None:
                out.append((start, n))
                start = None
    if start is not None:
        out.append((start, min(len(a), len(b))))
    merged = []
    for r in out:
        if merged and r[0] - merged[-1][1] < merge:
            merged[-1] = (merged[-1][0], r[1])
        else:
            merged.append(r)
    return merged


def stage_of(rng, stages):
    """The earliest stage whose diff from the previous build covers the range."""
    for name, (a, b) in stages:
        for (s, e) in ranges(a, b):
            if s <= rng[0] and rng[1] <= e:
                return name
    return "unattributed"


DATA_SITES = {
    0x1F13D0: "device-table records (67B0/67B1: family 0x78, did, val, cfg ptrs)",
    0x226600: "tile table (32 entries, PIPE_CONFIG 17)",
    0x226D18: "ASIC descriptor (caps 7/4/4/11 here; raster SE half 0x3A000012/0x2E)",
}


def site_of(data, rng):
    """The named site: the checksum header field, a data table, or the containing function."""
    if rng[0] < 0x400:
        return "PE optional header (checksum field at +64)"
    for start, label in DATA_SITES.items():
        if start <= rng[0] <= start + 0x100:
            return label
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    opt = pe + 24
    n = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    ib = struct.unpack_from("<Q", data, opt + 24)[0]
    secs = []
    for i in range(n):
        o = opt + optsz + i * 40
        name = data[o:o + 8].rstrip(b"\0").decode()
        vsz, va, rsz, ro = struct.unpack_from("<IIII", data, o + 8)
        secs.append((name, ib + va, vsz, ro, rsz))
    for name, v, vsz, ro, rsz in secs:
        if ro <= rng[0] < ro + rsz:
            va = v + (rng[0] - ro)
            starts = []
            if os.path.exists(INVENTORY):
                d = json.load(open(INVENTORY))
                for r in (d.get("records") or []):
                    if r.get("operation") == "list_procedures" and (
                            (r.get("subject") or {}).get("digest", {}).get("sha256", "") == STAGE_E_SHA):
                        starts = sorted(int(p["address"], 16) for p in r["normalized_result"]
                                        if p["address"].startswith("0x"))
            import bisect
            i2 = bisect.bisect_right(starts, va) - 1
            fn = starts[i2] if i2 >= 0 else None
            return "%s va %#x%s" % (name, va, (" in func %#x" % fn) if fn is not None else "")
    return "?"


def main():
    stock = open(STOCK, "rb").read()
    stagee = open(STAGE_E, "rb").read()
    assert sha(stock) == STOCK_SHA, "stock pack3 x64 hash mismatch"
    assert sha(stagee) == STAGE_E_SHA, "stageE hash mismatch"
    stages = []
    if os.path.exists(STAGE_C) and os.path.exists(STAGE_D):
        sc = open(STAGE_C, "rb").read()
        sd = open(STAGE_D, "rb").read()
        stages = [("A+C (records, tiles, caps)", (sc, stock)),
                  ("D (walk guard)", (sd, sc)),
                  ("E (accessor read)", (stagee, sd))]
    print("file_range\tsize\tstage\tsite\told_bytes\tnew_bytes")
    for rng in ranges(stagee, stock):
        old = stock[rng[0]:rng[1]]
        new = stagee[rng[0]:rng[1]]
        print("%#x..%#x\t%d\t%s\t%s\t%s\t%s" % (
            rng[0], rng[1], rng[1] - rng[0], stage_of(rng, stages), site_of(stagee, rng),
            old[:12].hex(), new[:12].hex()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
