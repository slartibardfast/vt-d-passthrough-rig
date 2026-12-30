#!/usr/bin/env python3
"""Grade one attribution-row boot from its own files, with four outcomes.

`plan/0012/attribution-row.md` fixes the stage bar: a boot counts when its boot log reaches
`ipnat.sys`, or when it carries the hang fingerprint. A lane reports clean only after it performs
its check, so this judge reads the evidence rather than the launcher's exit:

  INVALID   the KD log carries `pDriver at fault` (or a Fatal System Error), or the captor
            caught an exception other than the debugger's break-in: the boot crashed or froze on a
            fault. A crash is never a pass or a hang; the bugcheck code, its parameters and the
            faulting address are recorded. (Two ladder boots crashed in the grafted stub at
            +0x87c000 with bugcheck 0x50 parameter 8; a later boot froze at ati2mtag+0x11a7e3 with
            exception 0xc0000005; this judge must recognise them.)
  HANG      the hang fingerprint: no crash, the boot timed out, `ati2mtag.sys` loaded and no
            `ipnat.sys` line in the boot log.
  PASS      no crash, the boot log reaches `ipnat.sys`.
  UNJUDGED  anything else, including a boot whose guard never armed: the guard's `armed:` line
            in its log is recorded in `flags` as guard-never-armed, and per call/0054 decision 3 a
            boot that never armed is not counted and is replaced.
  A guard abort (`abort:` or `stop-load:` in the guard log) is INVALID: the registration says it
  is recorded as an abort and replaced, never counted as a pass or a hang.

The judge reads the sealed copy (`<run>/sealed/`, written at guest end by seal_evidence.py) and
never the live files: a live-written file can change after the guest ended (call/0056). A run with
no sealed/ copy is refused with a named reason; `--legacy` reads the unsealed recorded rows and
the verdict names it (`legacy-unsealed`), and `--guard-log` names the live guard log only in legacy
mode - the sealed verdict reads `sealed/guard.log`.

Usage: attribution-row-judge.py <run-dir> [--guard-log PATH] [--out PATH] [--legacy]
       Exit 0 for PASS or HANG, 1 for INVALID or UNJUDGED, 2 on an input error.
"""
import argparse
import json
import os
import re
import sys

FATAL = re.compile(r"Fatal System Error:\s*(0x[0-9A-Fa-f]{8})[^\n]{0,120}?\(([^)]*)\)")
DRIVER_FAULT = re.compile(
    r"pDriver at fault:.*?\*\*\*\s+(\S+)\s+-\s+Address\s+([0-9A-Fa-f]+)\s+base at\s+([0-9A-Fa-f]+)")
CAPTOR_EXC = re.compile(
    r"CAPTOR catch:.*?exc=(0x[0-9A-Fa-f]+)\s+addr=(0x[0-9A-Fa-f]+)\s+at\s+(\S+)\+(0x[0-9A-Fa-f]+)")


def read_bootlog(path):
    """The guest's ntbtlog is UTF-16LE; a zero-filled file is a crash before the write."""
    if not os.path.exists(path):
        return None
    raw = open(path, "rb").read()
    if raw.startswith(b"\xff\xfe") or b"\x00" in raw[:64]:
        text = raw.decode("utf-16-le", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    lines = [l.strip("\ufeff\r\n \t\x00") for l in text.splitlines()]
    return [l for l in lines if l]


def read_text(path):
    if not os.path.exists(path):
        return ""
    return open(path, "rb").read().decode("latin-1", errors="replace")


def parse_fault(kdc_text):
    """The last crash in the KD log: bugcheck code, parameters, faulting driver and address."""
    fatals = list(FATAL.finditer(kdc_text))
    drivers = list(DRIVER_FAULT.finditer(kdc_text))
    if not fatals and not drivers and "pDriver at fault" not in kdc_text:
        return None
    fault = {"occurrences": len(drivers)}
    if fatals:
        m = fatals[-1]
        fault["bugcheck"] = "0x%08X" % int(m.group(1), 16)
        params = [p.strip() for p in m.group(2).split(",") if p.strip()]
        fault["parameters"] = params
    if drivers:
        m = drivers[-1]
        fault["driver"] = m.group(1)
        address = int(m.group(2), 16)
        base = int(m.group(3), 16)
        fault["address"] = "0x%016X" % address
        fault["base"] = "0x%016X" % base
        fault["offset"] = "0x%x" % (address - base)
    return fault


def parse_captor_exception(kdc_text):
    """The last non-breakpoint exception the captor caught, if any (0x80000003 is the break-in)."""
    out = None
    for m in CAPTOR_EXC.finditer(kdc_text):
        exc = "0x%08x" % int(m.group(1), 16)
        if exc == "0x80000003":
            continue
        if out is None:
            out = {"occurrences": 0}
        out["occurrences"] += 1
        out["exception"] = exc
        out["address"] = "0x%016X" % int(m.group(2), 16)
        out["driver"] = m.group(3)
        out["offset"] = "0x%x" % int(m.group(4), 16)
    return out


def guard_state(path):
    text = read_text(path) if path else ""
    lines = [l.strip() for l in text.splitlines()]
    armed_lines = sum(1 for l in lines if l.startswith("armed:"))
    # A guard that armed and then died guarded nothing (2026-12-30): the last word has to be an arming.
    marks = [l.startswith("armed:") for l in lines if l.startswith(("armed:", "Traceback"))]
    refusals = sum(1 for l in lines if l.startswith("refused:"))
    aborts = [l for l in lines if l.startswith("abort:") or l.startswith("stop-load:")]
    return bool(marks and marks[-1]), {"path": path, "armed_lines": armed_lines, "refusals": refusals,
                             "aborts": len(aborts), "abort_reason": aborts[-1] if aborts else None}


def judge(run_dir, guard_log, base=None):
    base = base or run_dir
    kdc = read_text(os.path.join(base, "kdc-live.log"))
    if not kdc:
        kdc = read_text(os.path.join(base, "kdc-detached.log"))
    bootlog = read_bootlog(os.path.join(base, "evidence", "WINDOWS", "ntbtlog.txt"))
    run_json = {}
    rj = os.path.join(base, "run.json")
    if os.path.exists(rj):
        try:
            run_json = json.load(open(rj))
        except Exception:
            run_json = {}
    armed, guard = guard_state(guard_log)
    guard_aborted = guard["aborts"] > 0

    doc = {
        "run": os.path.basename(os.path.normpath(run_dir)),
        "outcome": "UNJUDGED",
        "reason": "",
        "guard_armed": armed,
        "guard_aborted": guard_aborted,
        "guard": guard,
        "flags": [],
        "run_outcome": run_json.get("outcome"),
        "fault": None,
        "ipnat_lines": 0,
        "ntbtlog_lines": len(bootlog) if bootlog is not None else None,
        "ntbtlog_last": bootlog[-1] if bootlog else None,
    }

    fault = parse_fault(kdc)
    if fault and (fault.get("driver") or fault.get("bugcheck")):
        doc["fault"] = fault
        doc["outcome"] = "INVALID"
        doc["reason"] = "crash: bugcheck %s parameter %s at %s (base %s, +%s)" % (
            fault.get("bugcheck", "?"),
            (fault.get("parameters") or ["?"])[0],
            fault.get("address", "?"), fault.get("base", "?"), fault.get("offset", "?"))
        return doc

    captor = parse_captor_exception(kdc)
    if captor:
        doc["fault"] = captor
        doc["outcome"] = "INVALID"
        doc["reason"] = "exception: %s at %s+%s (addr %s)" % (
            captor["exception"], captor["driver"], captor["offset"], captor["address"])
        return doc

    ipnat = [l for l in (bootlog or []) if "ipnat.sys" in l]
    ati = [l for l in (bootlog or []) if "ati2mtag.sys" in l]
    doc["ipnat_lines"] = len(ipnat)

    if guard_aborted:
        doc["outcome"] = "INVALID"
        doc["reason"] = "guard abort: %s" % guard["abort_reason"]
        return doc
    if not armed:
        doc["flags"].append("guard-never-armed")
        doc["outcome"] = "UNJUDGED"
        doc["reason"] = "the guard never armed: no 'armed:' line in %s" % (guard_log or "no guard log")
        return doc
    if ipnat:
        doc["outcome"] = "PASS"
        doc["reason"] = "the boot log reaches ipnat.sys and the KD log carries no fault"
        return doc
    if ati and run_json.get("outcome") == "timeout-killed":
        doc["outcome"] = "HANG"
        doc["reason"] = "the hang fingerprint: timeout, no fault, ati2mtag.sys loaded, no ipnat.sys"
        return doc
    doc["reason"] = ("the boot reached neither bar: ipnat=%d ati2mtag=%d run_outcome=%s"
                     % (len(ipnat), len(ati), run_json.get("outcome")))
    return doc


def sealed_manifest(run_dir):
    path = os.path.join(run_dir, "sealed", "SHA256SUMS")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        first = f.readline().strip()
    when = first[len("# sealed "):] if first.startswith("# sealed ") else None
    return {"manifest": path, "time": when}


def refusal(run_dir):
    return {
        "run": os.path.basename(os.path.normpath(run_dir)),
        "outcome": "UNJUDGED",
        "reason": ("refused: %s has no sealed/ copy; seal it with seal_evidence.py %s "
                   "(or pass --legacy to read the unsealed recorded rows, named in the verdict)"
                   % (run_dir, run_dir)),
        "flags": ["refused-unsealed"],
        "sealed": None,
    }


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("run_dir")
    ap.add_argument("--guard-log", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--legacy", action="store_true")
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    if not os.path.isdir(a.run_dir):
        print("input error: %s is not a run directory" % a.run_dir, file=sys.stderr)
        return 2
    sealed = os.path.join(a.run_dir, "sealed")
    if a.legacy:
        doc = judge(a.run_dir, a.guard_log)
        doc["sealed"] = None
        doc["flags"].append("legacy-unsealed")
    elif not os.path.isdir(sealed):
        doc = refusal(a.run_dir)
    else:
        sealed_guard = os.path.join(sealed, "guard.log")
        doc = judge(a.run_dir, sealed_guard if os.path.exists(sealed_guard) else None,
                    base=sealed)
        doc["sealed"] = sealed_manifest(a.run_dir)
        doc["flags"].append("judged-sealed")
    text = json.dumps(doc, indent=1, sort_keys=True)
    print(text)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text + "\n")
    return 0 if doc["outcome"] in ("PASS", "HANG") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
