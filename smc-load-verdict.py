#!/usr/bin/env python3
"""smc-load-verdict.py - does a run show the SMC loaded? (plan/0012#the-smc-load-judge)

Q1's bar, applied to one run directory's witnesses:

  1. the SMC image is the ucode: either the full SRAM hash equals the ucode's
     (9eac7983…), or - because a firmware that RUNS rewrites its own SRAM heap -
     the state says the firmware is running and a contiguous code run of at least
     8 KiB still equals the ucode;
  2. the SMC runs from firmware (`fw` true);
  3. the FIRMWARE_FLAGS interrupts-enabled bit is set (`flags & 1`);
  4. no SMC failure assert appears in the run's assert census (`[2660]`);
  5. on a debug-arm run, the driver-global event is signaled (when witnessed).

Witness files the run leaves behind: `smc-witness.json` (state and flags) and `smc-sram.bin`
(the SRAM read, hashed here). A missing witness grades No with its name; nothing is inferred.

Usage: smc-load-verdict.py <run-dir> [--ucode PATH]
       exit 0 loaded, 1 not, 2 input error
"""
import argparse
import hashlib
import json
import os
import sys

UCODE_SHA256 = "9eac7983d0a96d60a887b1da00874968e85191bdddea8d2da5dbae6e44990503"
LOAD_BYTES = 0x1FDEC
CODE_RUN_BYTES = 0x2000
DEFAULT_UCODE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "work", "linux-reference", "hawaii_smc.bin")
SMC_FAILURE_ASSERTS = ("cislands_hwmgr.c[2660]",)


def ucode_payload(path):
    try:
        blob = open(path, "rb").read()
    except OSError:
        return None
    size, offset = (int.from_bytes(blob[i:i + 4], "little") for i in (20, 24))
    if size != LOAD_BYTES or offset + size > len(blob):
        return None
    return blob[offset:offset + size]


def longest_common_run(a, b):
    best = run = 0
    for x, y in zip(a, b):
        if x == y:
            run += 1
            if run > best:
                best = run
        else:
            run = 0
    return best


def verdict(run_dir, ucode_path=DEFAULT_UCODE):
    reasons = []
    witness = os.path.join(run_dir, "smc-witness.json")
    sram = os.path.join(run_dir, "smc-sram.bin")
    w = None
    if os.path.exists(witness):
        try:
            w = json.load(open(witness))
        except json.JSONDecodeError as e:
            return False, ["smc-witness.json is not JSON (%s)" % e]
    if os.path.exists(sram):
        blob = open(sram, "rb").read()
        got = hashlib.sha256(blob).hexdigest()
        if len(blob) != LOAD_BYTES:
            reasons.append("SRAM image is %d bytes, the descriptor names %d" % (len(blob), LOAD_BYTES))
        if got != UCODE_SHA256:
            ref = ucode_payload(ucode_path) if ucode_path else None
            common = longest_common_run(blob, ref) if ref and len(blob) == len(ref) else 0
            running = bool(w and w.get("fw") is True and w.get("pc_moving") is True)
            if not (running and common >= CODE_RUN_BYTES):
                reasons.append("SRAM hash %s is not the ucode %s and its longest equal run is %d "
                               "bytes (a running firmware's code run needs %d)"
                               % (got[:12], UCODE_SHA256[:12], common, CODE_RUN_BYTES))
    else:
        reasons.append("no smc-sram.bin: the loaded image was not witnessed")
    if w is None:
        reasons.append("no smc-witness.json: the SMC state was not witnessed")
    else:
        if w.get("fw") is not True:
            reasons.append("the SMC is not running from firmware (fw=%r)" % (w.get("fw"),))
        flags = w.get("flags")
        if not isinstance(flags, int) or not flags & 1:
            reasons.append("FIRMWARE_FLAGS interrupts-enabled bit is not set (flags=%r)" % (flags,))
        if w.get("debug_arm") and w.get("event_signaled") is not True:
            reasons.append("debug-arm run: the driver-global event is not signaled")
    census = os.path.join(run_dir, "asserts.txt")
    if os.path.exists(census):
        text = open(census, errors="replace").read()
        for a in SMC_FAILURE_ASSERTS:
            if a in text:
                reasons.append("the SMC failure assert %s appears in the census" % a)
    return (not reasons), reasons


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--ucode", default=DEFAULT_UCODE,
                    help="the ucode reference (hawaii_smc.bin); absent leaves the full-hash path")
    a = ap.parse_args(argv[1:])
    if not os.path.isdir(a.run):
        print("input error: %s is not a directory" % a.run, file=sys.stderr)
        return 2
    ok, reasons = verdict(a.run, a.ucode)
    print("verdict: %s (%s)" % ("LOADED" if ok else "NOT LOADED", a.run))
    for r in reasons:
        print("  -", r)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
