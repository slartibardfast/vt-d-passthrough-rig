#!/usr/bin/env python3
"""Fold brief v4's phase A evidence into the report the brief asks for, and compute hold_min by the rule.

The rule was written down before the runs: `hold_min = ceil_to_10ms(2 x the maximum completion time over all
witnesses with signal, across all ten runs)`, never below 20 ms. A completion time is a measured first
change, or, for a witness already cleared at the loop's first read, that read's timestamp, which is a bound
and is labelled as one wherever it is used. Taking the bound rather than skipping the witness is the
conservative reading: it can only make the hold longer.

Usage: analyze-completion.py <phase-A dir> [--tsv out.tsv]
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path

WIT = ["W1", "W2", "W3", "W4", "W5", "W6"]
NAMES = {"W0": "CONFIG_MEMSIZE", "W1": "SCRATCH_REG0", "W2": "SCRATCH_REG1", "W3": "MC_SEQ_SUP_CNTL",
         "W4": "SDMA0_GFX_RB_RPTR", "W5": "SDMA1_GFX_RB_RPTR", "W6": "CP_ME_CNTL"}


def cell(w):
    """One witness's completion, in the form the report needs: a time, a bound, no signal, or never."""
    if w is None:
        return "?"
    if not w["signal"]:
        return "no-signal"
    if w.get("early_ms") is not None:
        return "<=%s" % w["early_ms"]
    if w.get("first_change_ms") is not None:
        return "%s" % w["first_change_ms"]
    return "never"


def value(w):
    """The number the hold rule uses for a witness, or None when the run says nothing."""
    if not w or not w["signal"]:
        return None
    if w.get("early_ms") is not None:
        return float(w["early_ms"])
    if w.get("first_change_ms") is not None:
        return float(w["first_change_ms"])
    return None


def load(d):
    rows = []
    for path in sorted(Path(d).glob("*-reset.json")):
        rep = json.loads(path.read_text())
        cw = rep.get("completion_watch")
        if not cw:
            continue
        run = path.name[: -len("-reset.json")]
        by = {w["id"]: w for w in cw.get("witnesses", [])}
        rows.append({"run": run, "cw": cw, "by": by, "path": str(path)})
    rows.sort(key=lambda r: (r["run"][0], int("".join(c for c in r["run"] if c.isdigit()) or 0)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--tsv")
    ap.add_argument("--state", default="", help="a file of run=state lines, or a state column is left blank")
    a = ap.parse_args()

    states = {}
    if a.state and Path(a.state).exists():
        for line in Path(a.state).read_text().splitlines():
            k, _, v = line.partition("=")
            states[k] = v

    rows = load(a.dir)
    if not rows:
        print("FAIL no phase A reset reports with a completion_watch block in %s" % a.dir)
        return 1

    print("%-6s %-11s %s  %-9s %-9s %-8s %-8s %-7s %s" % (
        "run", "state", "  ".join("%-11s" % w for w in WIT), "last_ms", "measured", "bound", "first_us",
        "loop_us", "signal/completed"))
    all_times, late, never, per_wit = [], [], [], {w: [] for w in WIT}
    for r in rows:
        cw = r["cw"]
        cells = [cell(r["by"].get(w)) for w in WIT]
        for w in WIT:
            v = value(r["by"].get(w))
            if v is not None:
                all_times.append(v)
                per_wit[w].append(v)
            elif r["by"].get(w) and r["by"][w]["signal"]:
                never.append((r["run"], w))
        if cw.get("completion_ms") is not None and float(cw["completion_ms"]) > 250:
            late.append(r["run"])
        print("%-6s %-11s %s  %-9s %-9s %-8s %-8s %-7s %s/%s" % (
            r["run"], states.get(r["run"], ""), "  ".join("%-11s" % c for c in cells),
            cw.get("completion_ms"), cw.get("completion_measured_ms"), cw.get("completion_bound"),
            cw.get("first_sample_us"), cw.get("loop_period_us_median"),
            cw.get("witnesses_with_signal"), cw.get("completed")))

    print("\n-- per witness, ms (min / median / max, n)")
    for w in WIT:
        v = sorted(per_wit[w])
        if not v:
            print("%-3s %-18s no completion reported" % (w, NAMES[w]))
            continue
        print("%-3s %-18s %s / %s / %s  (n=%d)" % (
            w, NAMES[w], v[0], v[len(v) // 2], v[-1], len(v)))

    worst = max(all_times) if all_times else None
    hold_min = None
    if worst is not None:
        hold_min = max(20, int(math.ceil((2 * worst) / 10.0)) * 10)
    print("\nheadline: anything completing after 250 ms: %s" % (", ".join(late) if late else "no"))
    if never:
        print("witnesses with signal that never completed: %s"
              % ", ".join("%s/%s" % (rn, w) for rn, w in never))
    print("worst completion over all signal witnesses, all runs: %s ms" % worst)
    print("hold_min by the pre-registered rule: %s" % hold_min)
    if hold_min:
        print("phase B gated parameters: gated:20:%d" % (hold_min * 4))
    bounds = [r["cw"].get("first_sample_us") for r in rows if r["cw"].get("first_sample_us")]
    if bounds:
        print("instrument resolution: first in-window sample at %s us (min) to %s us (max) over %d runs"
              % (min(bounds), max(bounds), len(bounds)))
    if a.tsv:
        with open(a.tsv, "w") as f:
            f.write("run\tstate\t%s\tcompletion_ms\tcompletion_measured_ms\tcompletion_bound\t"
                    "first_sample_us\tloop_period_us_median\twitnesses_with_signal\tcompleted\n"
                    % "\t".join(WIT))
            for r in rows:
                cw = r["cw"]
                f.write("%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n" % (
                    r["run"], states.get(r["run"], ""),
                    "\t".join(cell(r["by"].get(w)) for w in WIT),
                    cw.get("completion_ms"), cw.get("completion_measured_ms"), cw.get("completion_bound"),
                    cw.get("first_sample_us"), cw.get("loop_period_us_median"),
                    cw.get("witnesses_with_signal"), cw.get("completed")))
        print("wrote %s" % a.tsv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
