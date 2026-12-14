#!/usr/bin/env python3
"""smc-load-verdict.py - does a run show the SMC loaded? (plan/0012#the-smc-load-judge)

Q1's bar, applied to one run directory's witnesses:

  1. the SMC SRAM hash at the load address equals the ucode (9eac7983…);
  2. the SMC runs from firmware (`fw` true in the SMC state read);
  3. the FIRMWARE_FLAGS interrupts-enabled bit is set (`flags & 1`);
  4. no SMC failure assert appears in the run's assert census (`[2660]` and friends);
  5. on a debug-arm run, the driver-global event is signaled (when the witness is present).

The witnesses are files the run leaves behind: `smc-witness.json` (the SMC state and flags) and
`smc-sram.bin` (the full SRAM image, hashed here). A run without the witnesses grades No with the
missing witness named; nothing is inferred from absence.

Usage: smc-load-verdict.py <run-dir>     exit 0 pass, 1 no, 2 input error
"""
import hashlib
import json
import os
import sys

UCODE_SHA256 = "9eac7983d0a96d60a887b1da00874968e85191bdddea8d2da5dbae6e44990503"
LOAD_BYTES = 0x1FDEC
SMC_FAILURE_ASSERTS = ("cislands_hwmgr.c[2660]",)


def verdict(run_dir):
    reasons = []
    witness = os.path.join(run_dir, "smc-witness.json")
    sram = os.path.join(run_dir, "smc-sram.bin")
    if os.path.exists(witness):
        try:
            w = json.load(open(witness))
        except json.JSONDecodeError as e:
            return False, ["smc-witness.json is not JSON (%s)" % e]
    else:
        w = None
    if os.path.exists(sram):
        blob = open(sram, "rb").read()
        got = hashlib.sha256(blob).hexdigest()
        if len(blob) != LOAD_BYTES:
            reasons.append("SRAM image is %d bytes, the descriptor names %d" % (len(blob), LOAD_BYTES))
        if got != UCODE_SHA256:
            reasons.append("SRAM hash %s is not the ucode %s" % (got[:12], UCODE_SHA256[:12]))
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
        if w.get("debug_arm"):
            if w.get("event_signaled") is not True:
                reasons.append("debug-arm run: the driver-global event is not signaled")
    census = os.path.join(run_dir, "asserts.txt")
    if os.path.exists(census):
        text = open(census, errors="replace").read()
        for a in SMC_FAILURE_ASSERTS:
            if a in text:
                reasons.append("the SMC failure assert %s appears in the census" % a)
    return (not reasons), reasons


def main(argv):
    if len(argv) < 2:
        print("usage: smc-load-verdict.py <run-dir>", file=sys.stderr)
        return 2
    run = argv[1]
    if not os.path.isdir(run):
        print("input error: %s is not a directory" % run, file=sys.stderr)
        return 2
    ok, reasons = verdict(run)
    print("verdict: %s (%s)" % ("LOADED" if ok else "NOT LOADED", run))
    for r in reasons:
        print("  -", r)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
