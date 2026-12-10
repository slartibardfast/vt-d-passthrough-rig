#!/usr/bin/env python3
"""Read a pre-start acceptance run's cycle table and say whether every row carries its witnesses.

The acceptance rows claim more than "the boot passed": each cycle also has to show the branch the step
took, that the quirk stood down, that no config path died, and, on a cycle that wrote, the completion
sample the tool took during its hold. Those are four different files per cycle, and a summary table that
looks right can be missing any of them. This reads the table and the files it points at, and names what is
absent rather than trusting the row.

A row with a missing witness is a FAIL, not a skip: a cycle that produced no witness did not happen the
way the row says it did.

Usage: check-pre-start-cycles.py <cycles.tsv> [--step-log FILE] [--expect-branch reset,release-reset,boot,s3]
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

ACTING = ("reset", "release-reset")


def step_lines(path):
    if not path or not Path(path).exists():
        return []
    out = []
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"branch": "unparseable"})
    return out


def check(rows, steps, expect):
    problems = []
    for i, row in enumerate(rows, start=1):
        cycle = row.get("cycle") or str(i)
        branch = (row.get("branch") or "").strip()
        verdict = (row.get("verdict") or "").strip()
        quirk = (row.get("quirk") or "").strip()
        ffff = (row.get("poll_ffff") or row.get("poll_ffffffff") or "").strip()
        step = steps[i - 1] if i <= len(steps) else {}
        if verdict != "pass":
            problems.append("cycle %s: verdict is %s" % (cycle, verdict or "blank"))
        if branch not in expect:
            problems.append("cycle %s: branch %s is not one of %s" % (cycle, branch or "blank",
                                                                       ",".join(sorted(expect))))
        if quirk and quirk != "no-smc":
            problems.append("cycle %s: the quirk acted (%s), so the step did not land first"
                            % (cycle, quirk))
        if ffff not in ("0", ""):
            problems.append("cycle %s: %s config ffff reads" % (cycle, ffff))
        if branch in ACTING:
            if str(step.get("watch")) == "1":
                # Brief v4's rule: the step boots on a completion the witnesses established, so a row that
                # ran the watch has to carry the answer the watch gave, and it has to be the passing one.
                if step.get("completed") is not True:
                    problems.append("cycle %s: the watch ran and did not report a completed reset (completed=%s)"
                                    % (cycle, step.get("completed")))
                got = step.get("witnesses_completed")
                want = step.get("witnesses_with_signal")
                if not got or got != want:
                    problems.append("cycle %s: %s of %s signal witnesses completed" % (cycle, got, want))
                if not step.get("completion_witnesses"):
                    problems.append("cycle %s: the watch ran and the line carries no witness values" % cycle)
                else:
                    live = [w for w in step["completion_witnesses"]
                            if w.get("id") != "W0" and w.get("signal")
                            and w.get("before") == w.get("final")]
                    if live:
                        problems.append("cycle %s: %s signal witness(es) still on their pre-write value at "
                                        "window end (%s)" % (cycle, len(live),
                                                             ",".join(w["id"] for w in live)))
            comp = step.get("completion")
            if not comp:
                problems.append("cycle %s: an acting branch with no completion sample recorded" % cycle)
            elif comp.get("sentinel") != step.get("sentinel"):
                problems.append("cycle %s: the completion sentinel %s is not the one the step marked %s"
                                % (cycle, comp.get("sentinel"), step.get("sentinel")))
            if not step.get("scope_at_write"):
                problems.append("cycle %s: an acting branch that names no write scope" % cycle)
            if not any(str(a.get("cmd", "")).startswith("unmark") for a in step.get("actions", [])):
                problems.append("cycle %s: marked a sentinel and never put it back" % cycle)
        if branch == "boot":
            if any(str(a.get("cmd", "")).startswith(("reset ", "snap ", "smc-start"))
                   for a in step.get("actions", [])):
                problems.append("cycle %s: the direct-boot branch recorded an action" % cycle)
            # the gate's posted test was re-keyed to asic_init_complete on 2026-12-10
            # (baco-superset-20261210.md); a pre-re-key line falls back to `posted`
            before = step.get("before") or {}
            posted = (before.get("asic_init_complete") if "asic_init_complete" in before
                      else before.get("posted"))
            if posted is not False:
                problems.append("cycle %s: the direct-boot branch, but the card did not read unposted"
                                % cycle)
        if branch == "s3" and not any("rtcwake" in str(a.get("cmd", ""))
                                     for a in step.get("actions", [])):
            problems.append("cycle %s: the suspend branch recorded no suspend" % cycle)
        status = "ok" if not any(p.startswith("cycle %s:" % cycle) for p in problems) else "FAIL"
        print("%-7s %-8s %-14s %-8s %-8s %s" % (cycle, verdict or "-", branch or "-", quirk or "-",
                                                ffff or "-", status))
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cycles")
    ap.add_argument("--step-log", default="work/evidence/pre-start-reset.jsonl")
    ap.add_argument("--expect-branch", default="reset,release-reset,boot,s3")
    a = ap.parse_args()

    expect = {b.strip() for b in a.expect_branch.split(",") if b.strip()}
    with open(a.cycles, newline="") as f:
        rows = [r for r in csv.DictReader(f, delimiter="\t")]
    if not rows:
        print("FAIL %s holds no cycle rows" % a.cycles)
        return 1
    # The step log grows for every launch in the session, so align it to this run by taking the last
    # len(rows) lines. A run whose table is longer than the log since the last run is caught by the
    # per-cycle checks, which is where a misattribution shows up as a branch that contradicts its actions.
    steps = step_lines(a.step_log)[-len(rows):]
    print("%-7s %-8s %-14s %-8s %-8s %s" % ("cycle", "verdict", "branch", "quirk", "ffff", "witnesses"))
    problems = check(rows, steps, expect)
    for p in problems:
        print("   " + p)
    print("-- %d cycle(s), %d problem(s)" % (len(rows), len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
