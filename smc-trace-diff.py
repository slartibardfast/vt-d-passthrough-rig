#!/usr/bin/env python3
"""smc-trace-diff.py - normalize and align a hardware SMC trace with an SMC model trace.

A QEMU `vfio_region_write` trace (region 5, offsets 0x200..0x21c) is the hardware-side record
of guest writes to the card's four SMC index/data pairs (pair p index at 0x200+8p, data at
0x204+8p). It is write-only: data reads are invisible to it. The SMC behaviour model
(smc_model.py) logs index writes, data reads and data writes with the state at the time; its
data reads are dropped for the alignment, since the hardware side cannot carry them.

Both sides normalize to one sequence of (pair, index, data-write) events:

  ('index', pair, value)            an index write: pair p's index register <- value
  ('data-write', pair, index, value) a data write: value <- index (the pair's last written index)

The aligner reports the common prefix, the first divergent event, and the events one side has
and the other lacks (difflib opcodes: hardware-only delete, model-only insert, replace both).

Usage: smc-trace-diff.py --hardware <vfio-trace.log> --model <model-trace.tsv> [--json]
       The model trace is the smc_model.SMCModel.trace_tsv() TSV (kind, pair, address, value,
       state), or a JSON list of the same dicts.
Always printed: the write-only limit of the hardware trace.
"""
import argparse
import difflib
import json
import re
import sys

HW_LINE = re.compile(
    r"vfio_region_write\s+\(\S+:region5\+0x([0-9a-fA-F]+),\s*(0x[0-9a-fA-F]+),\s*(\d+)\)")
PAIR_BASE = 0x200
PAIR_STRIDE = 8
PAIRS = 4
NOTE = ("note: the hardware trace is write-only; data reads are invisible to it")

# (pair, data-write) shape: an index write is ('index', pair, value); a data write is
# ('data-write', pair, index, value).


def normalize_hardware(path):
    """Parse a QEMU vfio_region_write trace into (pair, index, data-write) events."""
    events = []
    indexes = {}
    with open(path) as f:
        for line in f:
            m = HW_LINE.search(line)
            if not m:
                continue
            off = int(m.group(1), 16)
            value = int(m.group(2), 16)
            if not (PAIR_BASE <= off < PAIR_BASE + PAIRS * PAIR_STRIDE):
                continue
            rel = off - PAIR_BASE
            pair, half = rel // PAIR_STRIDE, rel % PAIR_STRIDE
            if half == 0:
                indexes[pair] = value
                events.append(("index", pair, value))
            elif half == 4:
                events.append(("data-write", pair, indexes.get(pair, 0), value))
    return events


def normalize_model(trace):
    """Parse an SMC model trace (TSV path or JSON path/list) into the same events."""
    if isinstance(trace, str):
        if trace.lstrip().startswith("["):
            raw = json.load(open(trace))
        else:
            raw = []
            with open(trace) as f:
                header = f.readline()
                if not header.startswith("kind"):
                    raise SystemExit("model trace %s is neither JSON nor a kind/... TSV" % trace)
                for line in f:
                    if not line.strip():
                        continue
                    kind, pair, address, value, state = line.rstrip("\n").split("\t")
                    raw.append({"kind": kind, "pair": int(pair), "address": int(address, 16),
                                "value": int(value, 16), "state": state})
    else:
        raw = trace
    events = []
    indexes = {}
    for ev in raw:
        kind = ev["kind"]
        pair = int(ev["pair"])
        if kind == "index-write":
            value = int(ev["value"])
            indexes[pair] = value
            events.append(("index", pair, value))
        elif kind == "data-write":
            events.append(("data-write", pair, indexes.get(pair, 0), int(ev["value"])))
        # data-read is invisible to the hardware side and is dropped
    return events


def fmt(ev):
    if ev[0] == "index":
        return "index pair=%d value=0x%x" % (ev[1], ev[2])
    return "data-write pair=%d index=0x%x value=0x%x" % (ev[1], ev[2], ev[3])


def align(hw, model):
    """Align two normalized sequences; report prefix, first divergence, and one-sided events."""
    sm = difflib.SequenceMatcher(a=hw, b=model, autojunk=False)
    opcodes = sm.get_opcodes()
    prefix = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            prefix += i2 - i1
        else:
            first = (tag, i1, i2, j1, j2)
            break
    else:
        first = None
    hw_only, model_only = [], []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            continue
        hw_only.extend(hw[i1:i2])
        model_only.extend(model[j1:j2])
    result = {
        "hardware_events": len(hw),
        "model_events": len(model),
        "matched_prefix": prefix,
        "identical": first is None,
        "first_divergence": None,
        "hardware_only": [fmt(e) for e in hw_only],
        "model_only": [fmt(e) for e in model_only],
    }
    if first is not None:
        tag, i1, i2, j1, j2 = first
        h = hw[i1] if i1 < len(hw) else None
        m = model[j1] if j1 < len(model) else None
        result["first_divergence"] = {
            "position": i1,
            "tag": tag,
            "hardware": fmt(h) if h else None,
            "model": fmt(m) if m else None,
        }
    return result


def render(result, hardware_path=None, model_path=None):
    lines = []
    if hardware_path:
        lines.append("# hardware trace %s" % hardware_path)
    if model_path:
        lines.append("# model trace %s" % model_path)
    lines.append(NOTE)
    lines.append("hardware events: %d  model events: %d  matched prefix: %d" % (
        result["hardware_events"], result["model_events"], result["matched_prefix"]))
    if result["identical"]:
        lines.append("alignment: identical after normalization")
    else:
        d = result["first_divergence"]
        lines.append("first divergence at position %d (%s): hardware=%s model=%s" % (
            d["position"], d["tag"], d["hardware"], d["model"]))
    lines.append("hardware-only events: %d" % len(result["hardware_only"]))
    for e in result["hardware_only"]:
        lines.append("  - " + e)
    lines.append("model-only events: %d" % len(result["model_only"]))
    for e in result["model_only"]:
        lines.append("  + " + e)
    return "\n".join(lines) + "\n"


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--hardware", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    hw = normalize_hardware(a.hardware)
    model = normalize_model(a.model)
    result = align(hw, model)
    if a.json:
        result["note"] = NOTE
        print(json.dumps(result, indent=1, sort_keys=True))
    else:
        sys.stdout.write(render(result, a.hardware, a.model))
    return 0 if result["identical"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
