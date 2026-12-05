#!/usr/bin/env python3
"""Look for a landmark in the SMC's program counter after the config write, as a completion estimate.

Brief v4's revised item (a): the in-window register reads are withdrawn because they polled blocks held in
reset, but the SMC's program counter is read through the indirect port and is permitted. If the firmware moves
from one place to another after the write, the moment it moves is a landmark: it says the firmware had begun,
or had finished, whatever it does around a config reset. This reads the campaign's forty existing traces and
reports, per trace, the first sustained move of the counter after the window opened.

Two kinds of move are worth telling apart and both are reported. A **range change** crosses the boundary the
campaign already uses between the boot ROM and the SRAM firmware. A **neighbourhood change** stays inside one
range but moves by more than the script can be walking, which is what a handler being entered looks like. The
classifier is deliberately simple and its limits are printed with it: it has no symbol table, so a landmark is a
time at which the counter was somewhere new and stayed there, not a time at which a named function returned.

Usage: analyze-pc-traces.py <pctraces.csv> [--evidence DIR] [--settle N] [--distance 0x400]
"""
import argparse
import csv
import json
import os
import statistics
import sys

SMC_FIRMWARE_PC = 0x20000


def classify(pc):
    if pc == 0xFFFFFFFF:
        return "all-ones"
    if pc == 0:
        return "zero"
    return "firmware" if pc >= SMC_FIRMWARE_PC else "rom"


def load(path):
    out = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            t = row.get("t_ms") or row.get("t_ns") or ""
            pc = row.get("pc") or ""
            if not t or not pc:
                continue
            out.append((float(t), int(pc, 16)))
    return out


def sustained_move(samples, settle, distance):
    """The first index after which every one of the next `settle` samples sits `distance` away from the start.

    A single sample that jumps and comes back is the counter being read mid-update; a run of them is the counter
    living somewhere else. `settle` is how many consecutive samples have to agree.
    """
    if not samples:
        return None
    start = samples[0][1]
    for i in range(1, len(samples)):
        window = samples[i:i + settle]
        if len(window) < settle:
            break
        if all(abs(pc - start) >= distance for _, pc in window):
            return i, samples[i][0], start, samples[i][1]
    return None


def range_change(samples):
    """The first sample whose class differs from the first sample's class and stays different."""
    if not samples:
        return None
    start = classify(samples[0][1])
    for i in range(1, len(samples)):
        cls = classify(samples[i][1])
        if cls != start:
            rest = {classify(pc) for _, pc in samples[i:]}
            if rest == {cls}:
                return i, samples[i][0], start, cls
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("summary")
    ap.add_argument("--evidence", default="work/evidence/depth-20261204T1743Z-session4")
    ap.add_argument("--settle", type=int, default=8)
    ap.add_argument("--distance", type=lambda v: int(v, 0), default=0x400)
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.summary)))
    post = [r for r in rows if r["phase"] in ("trace_after_cfg", "trace_after_halt", "smoke")]
    print("%-8s %-16s %-6s %-10s %-12s %-22s %s" % (
        "row", "phase", "n", "first", "range", "sustained move", "note"))
    landmarks = []
    for r in post:
        trace = r["trace"]
        base = os.path.join(a.evidence, trace)
        path = base if os.path.exists(base) and base.endswith(".csv") else base + ".csv"
        if os.path.exists(base) and base.endswith(".json"):
            # The after-write samples are embedded in the reset report under the phase's own key, and their
            # clock starts when the trace started rather than at the write: the tool polls for the posting
            # before it traces, so this window is a later slice of the same run.
            doc = json.load(open(base))
            block = doc.get(r["phase"]) or {}
            samples = [(float(x["t_ms"]), int(str(x["pc"]), 16))
                       for x in block.get("samples", []) if "t_ms" in x and "pc" in x]
            origin = "embedded, first sample at %s ms" % (samples[0][0] if samples else "none")
        elif os.path.exists(path):
            samples = load(path)
            origin = "csv"
        else:
            print("%-8s %-16s %-6s %s" % (r["row"], r["phase"], r["samples"], "trace missing: " + base))
            continue
        if not samples:
            print("%-8s %-16s %-6s %s" % (r["row"], r["phase"], r["samples"], "trace empty"))
            continue
        rc = range_change(samples)
        sm = sustained_move(samples, a.settle, a.distance)
        note = origin
        if r["phase"] == "trace_after_cfg" and sm:
            landmarks.append(sm[1])
            note = "landmark after the write"
        print("%-8s %-16s %-6d %-10s %-12s %-22s %s" % (
            r["row"], r["phase"], len(samples), hex(samples[0][1]), classify(samples[0][1]),
            ("%.3f ms %s->%s" % (sm[1], hex(sm[2]), hex(sm[3]))) if sm else "none",
            ("range to %s at %.3f ms" % (rc[3], rc[1]) if rc else "no range change") + (" " + note if note else "")))

    print("\n-- landmarks from the after-write traces")
    if landmarks:
        print("n=%d  min=%.3f ms  median=%.3f ms  max=%.3f ms" % (
            len(landmarks), min(landmarks), statistics.median(landmarks), max(landmarks)))
        print("These are times at which the counter settled somewhere new, not named function entries. A trace")
        print("with a landmark is evidence the firmware moves after the write; the time is its first sustained")
        print("move, which bounds nothing tighter than the sampling period of the trace.")
    else:
        print("none: no after-write trace shows the counter settling anywhere new within its window")
    return 0


if __name__ == "__main__":
    sys.exit(main())
