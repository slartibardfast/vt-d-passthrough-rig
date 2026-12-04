#!/usr/bin/env python3
"""Put every SMC program-counter trace the campaign took into one CSV (plan/0011).

The PC traces are the witness for who is running the card. A counter parked at zero is a halted SMC, a
counter moving in the 0x3000 range is the boot ROM's loop, and a counter at 0x20000 and above is loaded
firmware. `hawaii_cfg_reset.py` writes the samples of a stand-alone `pc-trace` run into a CSV beside its
report, and the samples of the three windows around a reset into the report's own JSON. This reads both,
labels every sample with the class its value falls in, and writes one long CSV plus a per-window table,
so the model's claims rest on counts rather than on prose.

The class bounds are the values this campaign measured, and each one cites the rows that measured it. A
sample outside every bound is labelled `other` and counted, never folded into a class.

Usage: pc-trace-summary.py <EVIDENCE_DIR> [--out FILE] [--quiet]
"""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

# Bounds are ranges of SMC_PC_C as read off the card, with the rows that read them.
RANGES = {
    "zero": ([(0x00000000, 0x00000000)],
             "SMC_PC_C reads zero while the clock is halted (X1n, X2, the rescue rows)"),
    "rom": ([(0x00003000, 0x00003fff)],
            "the boot ROM loop, 17 addresses between 0x00003178 and 0x00003370 (X0, X0-O, X1)"),
    "firmware": ([(0x00020000, 0x0003ffff)],
                 "loaded SRAM firmware, low 0x0002036c and high 0x00038210 (X2, X2-O, X3)"),
}


def classify(pc):
    for name, (spans, _) in RANGES.items():
        for lo, hi in spans:
            if lo <= pc <= hi:
                return name
    return "other"


def find_traces(node, path="report"):
    """Every list of PC samples inside a report, wherever the tool nested it.

    The tool answers `pc-trace` with a `trace` object and answers a traced `reset` with three window
    objects, `trace_pre`, `trace_after_cfg` and `trace_after_halt`. Reading the shape rather than the
    key names means a fourth window would be counted without editing this file.
    """
    out = []
    if isinstance(node, dict):
        samples = node.get("samples")
        if isinstance(samples, list) and any(isinstance(s, dict) and "pc" in s for s in samples):
            out.append((path, node))
        for key, value in node.items():
            if key != "samples":
                out.extend(find_traces(value, "%s.%s" % (path, key)))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            out.extend(find_traces(value, "%s[%d]" % (path, i)))
    return out


def sources(root):
    """(row, phase, samples, provenance) for every trace in every report under the evidence dir.

    Only the JSON reports are read. `hawaii_cfg_reset.py` also writes a CSV beside the report for a
    stand-alone trace run, and it carries the same samples, so reading both would count each window
    twice. The report is the record; the CSV is a convenience copy.
    """
    out = []
    for report in sorted(root.glob("*/*.json")):
        try:
            data = json.loads(report.read_text())
        except (OSError, ValueError):
            continue
        row = report.parent.name
        stem = report.name[:-len(".json")]
        for path, node in find_traces(data):
            phase = path.split(".")[-1]
            if phase == "trace":
                phase = stem
            samples = [{"t_ms": s.get("t_ms", 0.0),
                        "pc": int(s["pc"], 16) if isinstance(s["pc"], str) else s["pc"]}
                       for s in node["samples"] if isinstance(s, dict) and "pc" in s]
            out.append((row, phase, samples, str(report.relative_to(root))))
    return out


def summarise(row, phase, samples, provenance):
    pcs = [s["pc"] for s in samples]
    ts = [float(s["t_ms"]) for s in samples]
    classes = Counter(classify(pc) for pc in pcs)
    nonzero = [pc for pc in pcs if pc]
    blob = (provenance + phase + repr(len(samples))).encode()
    return {
        "row": row, "phase": phase, "trace": provenance,
        "samples": len(samples), "distinct_pcs": len(set(pcs)),
        "zero": classes["zero"], "rom": classes["rom"],
        "firmware": classes["firmware"], "other": classes["other"],
        "low": "0x%08x" % min(nonzero) if nonzero else "",
        "high": "0x%08x" % max(nonzero) if nonzero else "",
        "span_ms": "%.3f" % (max(ts) - min(ts)) if ts else "",
        "sha256": hashlib.sha256(blob).hexdigest()[:16],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("evidence")
    ap.add_argument("--out", default="")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    root = Path(a.evidence)
    rows = []
    lines = ["row,phase,t_ms,pc,pc_class"]
    for row, phase, samples, provenance in sources(root):
        rows.append(summarise(row, phase, samples, provenance))
        for s in samples:
            lines.append("%s,%s,%.3f,0x%08x,%s" % (row, phase, float(s["t_ms"]), s["pc"],
                                                   classify(s["pc"])))
    rows.sort(key=lambda r: (r["row"], r["phase"]))

    if a.out:
        Path(a.out).write_text("".join(l + "\n" for l in lines))
    if not a.quiet:
        print("%-6s %-16s %7s %8s %6s %5s %8s %5s %-11s %-11s %9s  %s"
              % ("row", "phase", "samples", "distinct", "zero", "rom", "firmware", "other",
                 "low", "high", "span_ms", "trace"))
        for r in rows:
            print("%-6s %-16s %7d %8d %6d %5d %8d %5d %-11s %-11s %9s  %s"
                  % (r["row"], r["phase"], r["samples"], r["distinct_pcs"], r["zero"], r["rom"],
                     r["firmware"], r["other"], r["low"], r["high"], r["span_ms"], r["trace"]))
        total = Counter()
        for r in rows:
            for k in ("samples", "zero", "rom", "firmware", "other"):
                total[k] += r[k]
        print("-- %d trace window(s), %d samples: %d zero, %d rom, %d firmware, %d other"
              % (len(rows), total["samples"], total["zero"], total["rom"], total["firmware"],
                 total["other"]))
        for name, (_, cite) in RANGES.items():
            print("   %-9s %s" % (name, cite))
        if a.out:
            print("   long form: %s (%d lines)" % (a.out, len(lines)))
    return 0


if __name__ == "__main__":
    main()
