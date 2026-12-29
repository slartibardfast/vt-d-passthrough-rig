#!/usr/bin/env python3
"""smc-load-verdict.py - does a run show the SMC loaded? (plan/0012#the-smc-load-judge)

Q1's bar, applied to one run directory's witnesses:

  1. the run carries the evidence chain (dc's ruling, 2026-12-14): the runtime descriptor
     the uploader was handed names the ucode (size 0x1FDEC, load 0x20000), and the
     candidate's own uploader was shown in emulation to write that ucode byte for byte.
     The SRAM snapshot clause is withdrawn because no host-readable moment exists at
     which SRAM holds the image: the port commits on the latch clear, and that clear
     starts the firmware (four reads at four moments, one signature, first diff 0x15);
  2. the card's SRAM holds the image (call/0066): `smc-after.bin`, read as words, equals the
     ucode in every code word (`smc_image_match.py`). The snapshots the ruling above set aside
     were compared byte for byte across a byte-order difference; read as words they match;
  3. the SMC runs from firmware (`fw` true);
  4. the FIRMWARE_FLAGS interrupts-enabled bit is set (`flags & 1`);
  5. no SMC failure assert appears in the run's assert census (`[2660]`);
  6. on a debug-arm run, the driver-global event is signaled (when witnessed).

Witness files the run leaves behind: `smc-witness.json` (state and flags),
`smc-load-evidence.json` (the descriptor and the emulation result), and optionally
`smc-after.bin` (the post-run SRAM read the launcher takes). A missing witness grades No
with its name; nothing is inferred.

Usage: smc-load-verdict.py <run-dir> [--ucode PATH]
       exit 0 loaded, 1 not, 2 input error
"""
import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import smc_image_match  # noqa: E402

UCODE_SHA256 = "9eac7983d0a96d60a887b1da00874968e85191bdddea8d2da5dbae6e44990503"
LOAD_BYTES = 0x1FDEC
LOAD_STAGE = "evidence-chain"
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


def verdict(run_dir, ucode_path=DEFAULT_UCODE):
    reasons = []
    witness = os.path.join(run_dir, "smc-witness.json")
    sram = os.path.join(run_dir, "smc-after.bin")
    w = None
    if os.path.exists(witness):
        try:
            w = json.load(open(witness))
        except json.JSONDecodeError as e:
            return False, ["smc-witness.json is not JSON (%s)" % e]
    evidence = os.path.join(run_dir, "smc-load-evidence.json")
    if not os.path.exists(evidence):
        reasons.append("no smc-load-evidence.json: the load's evidence chain was not recorded")
    else:
        try:
            ev = json.load(open(evidence))
        except json.JSONDecodeError as e:
            ev = None
            reasons.append("smc-load-evidence.json is not JSON (%s)" % e)
        if ev is not None:
            desc = ev.get("descriptor") or {}
            if desc.get("size") != LOAD_BYTES or desc.get("load") != 0x20000:
                reasons.append("the runtime descriptor does not name the ucode (size=%r load=%r)"
                               % (desc.get("size"), desc.get("load")))
            emu = ev.get("emulation") or {}
            if emu.get("equal") is not True:
                reasons.append("the emulation did not show the copy equal to the ucode")
            elif emu.get("ucode_sha256") != UCODE_SHA256:
                reasons.append("the emulation names a different ucode (%r)" % (emu.get("ucode_sha256"),))
            if not ev.get("candidate_sha256"):
                reasons.append("the evidence chain does not name the candidate it describes")
            if not ev.get("ruling"):
                reasons.append("the evidence chain does not cite the ruling that admitted it")
    payload = ucode_payload(ucode_path)
    if payload is None:
        reasons.append("no usable ucode reference at %s" % ucode_path)
    elif not os.path.exists(sram):
        reasons.append("no smc-after.bin: the loaded image was not read")
    else:
        m = smc_image_match.match(open(sram, "rb").read(), payload)
        if not m["match"]:
            reasons.append("the SRAM does not hold the ucode (%s)" % m["reason"])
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
