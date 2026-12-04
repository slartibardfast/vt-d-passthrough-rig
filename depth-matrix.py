#!/usr/bin/env python3
"""
depth-matrix.py - one row per trial of a reset-depth session, read from its evidence
directory (plan/0011, the reset-depth runbook's report).

Usage: depth-matrix.py SESSION_EVIDENCE_DIR [--csv OUT] [--markdown]

For each trial directory that holds a diff.json, the row reads: pre.json (the SMC reading
before the rung), reset.json when the rung was a reset mode (its poll window and verdict),
the run directory named in boot.launcher.txt (the quirk's trace events and the guest's
outcome), and boot.journal.txt (DMAR faults and bus-reset lines between the kmsg marks).
A trial starts after-pass when the boot before it passed, otherwise after-fail; the boot
before the first trial is first-boot.launcher.txt when the session has one. A boot passes
when its report shows a connector enabled, which is how the launcher prints a working
guest. Every verdict is the tool's own or the guest's own log line: nothing is re-judged
here. The default output is a markdown table; --csv writes the same rows as CSV.
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

PASS_RE = re.compile(r"enabled=enabled")
RUN_DIR_RE = re.compile(r"run directory: (\S+)")
REPORT_RE = re.compile(r"report written to /dev/vda \((\d+) bytes\)")
GUEST_ERROR_RE = re.compile(r"amdgpu [0-9:.]+: .*(\*ERROR\*.*|Fatal error.*)")
TRACE_RE = re.compile(r"vfio_quirk_ati_bonaire_reset_?([a-z_]*)")


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def boot_outcome(launcher, run_dir):
    text = launcher.read_text() if launcher.exists() else ""
    report = REPORT_RE.search(text)
    row = {"report_bytes": report.group(1) if report else "",
           "launcher_exit": (re.search(r"launcher exit: (\d+)", text) or [None, ""])[1]}
    if PASS_RE.search(text):
        row["function"], row["guest_line"] = "pass", ""
    else:
        line = ""
        if run_dir is not None and (run_dir / "serial.log").exists():
            for l in (run_dir / "serial.log").read_text(errors="replace").splitlines():
                if GUEST_ERROR_RE.search(l):
                    line = l.split("] ", 1)[-1].strip()
                    break
        row["function"], row["guest_line"] = "fail", line
    return row


def trial_row(session, trial_dir, start_state):
    pre, diff = load(trial_dir / "pre.json"), load(trial_dir / "diff.json")
    reset = load(trial_dir / "reset.json")
    launcher = trial_dir / "boot.launcher.txt"
    run_match = RUN_DIR_RE.search(launcher.read_text()) if launcher.exists() else None
    run_dir = Path(run_match.group(1)) if run_match else None
    trace = ""
    if run_dir is not None and (run_dir / "trace.log").exists():
        events = [m.group(1) for m in map(TRACE_RE.match, (run_dir / "trace.log").read_text().splitlines()) if m]
        trace = ",".join(e for e in events if e)
    journal = trial_dir / "boot.journal.txt"
    jtext = journal.read_text(errors="replace") if journal.exists() else ""
    rung = "nothing" if not reset else " ".join(
        x for x in (reset.get("mode"), reset.get("scope"), "--force" if "force" in (reset.get("label") or "") else None,
                    "--quiesce" if any("halted" in s for s in reset.get("steps", [])) and reset.get("mode") == "reset" else None) if x)
    poll = reset.get("poll") or {}
    outcome = boot_outcome(launcher, run_dir)
    return {
        "trial": trial_dir.name, "start_state": start_state, "rung": rung,
        "smc_running_before": pre.get("smc", {}).get("smc_running", ""),
        "mmio_live_before": pre.get("mmio_live", ""),
        "posted_before": pre.get("posted", pre.get("mmio_live", "")),
        "config_memsize_before": pre.get("config_memsize", ""),
        "depth": "; ".join("%s=%s" % kv for kv in (diff.get("domains") or {}).items()),
        "config_bytes_changed": len(diff.get("config_bytes_changed") or []),
        "poll_reads": poll.get("reads", ""), "poll_ff_reads": poll.get("ffffffff_reads", ""),
        "mmio_live_after": reset.get("mmio_live_after", ""),
        "quirk_trace": trace,
        "function": outcome["function"], "guest_line": outcome["guest_line"],
        "report_bytes": outcome["report_bytes"],
        "dmar_faults": sum(1 for l in jtext.splitlines() if re.search(r"DMAR.*(fault|error|Telemetry)", l)),
        "bus_reset_lines": sum(1 for l in jtext.splitlines() if re.search(r"secondary bus reset|pci_reset_bus|resetting", l, re.I)),
        "evidence": str(trial_dir),
    }


def session_rows(session):
    first = session / "first-boot.launcher.txt"
    if first.exists():
        state = "after-pass" if PASS_RE.search(first.read_text()) else "after-fail"
    else:
        state = "unknown"
    trials = [d for d in session.iterdir() if (d / "diff.json").exists()]
    # run order is the order of the pre snaps, not the alphabet: the directory names are content names
    trials.sort(key=lambda d: (load(d / "pre.json").get("time_utc") or "", d.name))
    rows = []
    for d in trials:
        row = trial_row(session, d, state)
        rows.append(row)
        state = "after-pass" if row["function"] == "pass" else "after-fail"
    return rows


COLUMNS = ["trial", "rung", "start_state", "smc_running_before", "depth", "config_bytes_changed",
           "poll_reads", "poll_ff_reads", "mmio_live_after", "quirk_trace", "function", "guest_line",
           "report_bytes", "dmar_faults", "bus_reset_lines", "mmio_live_before", "posted_before",
           "config_memsize_before", "evidence"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session")
    ap.add_argument("--csv")
    ap.add_argument("--markdown", action="store_true")
    a = ap.parse_args()
    rows = session_rows(Path(a.session))
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in COLUMNS})
    shown = [c for c in COLUMNS if c in ("trial", "rung", "start_state", "smc_running_before", "depth",
                                         "config_bytes_changed", "poll_ff_reads", "quirk_trace", "function")]
    print("| " + " | ".join(shown) + " |")
    print("|" + "---|" * len(shown))
    for r in rows:
        print("| " + " | ".join(str(r.get(c, "")) for c in shown) + " |")
    for r in rows:
        if r["guest_line"]:
            print("%s: guest: %s" % (r["trial"], r["guest_line"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
