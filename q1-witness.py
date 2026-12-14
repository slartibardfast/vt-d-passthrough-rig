#!/usr/bin/env python3
"""q1-witness.py - turn a run's artifacts into the SMC-load judge's witnesses.

Inputs a run directory that the launcher leaves behind:
  - `smc-after.bin`: the full 0x20000-byte SRAM read at 0x20000;
  - `smc-after.json`: the SMC state (smc_firmware, smc_clock_on, smc_pc_c);
  - a KD log (`kdc-live.log` or `kd-*.log`) carrying the assert lines.
and writes into the same directory:
  - `smc-sram.bin`: the descriptor's 0x1FDEC bytes from the SRAM read;
  - `smc-witness.json`: stage, fw, clock, pc, flags (from `--flags`, the FIRMWARE_FLAGS
    read taken while the guest is gone), and the debug-arm event if given. The stage
    defaults to `post-run` because that is where the collector reads; a witness taken
    at the uploader's return passes `--stage upload-return`, and only that stage can
    prove the load;
  - `asserts.txt`: the assert lines the log carries.

The flags read is a live card read and is passed in by the caller (the card
must be free of the guest): `--flags 0x...` records what was read.

Usage: q1-witness.py <run-dir> [--flags 0xN] [--event-signaled 0|1]
                     [--stage post-run|upload-return]
"""
import argparse
import json
import os
import re
import sys

LOAD_BYTES = 0x1FDEC
ASSERT = re.compile(r"(cislands_\w+\.c\[\d+\]|PowerPlay[^\n]*|ati2mtag[^\n]*assert[^\n]*)", re.I)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--flags", type=lambda x: int(x, 0), default=None)
    ap.add_argument("--event-signaled", type=int, default=None)
    ap.add_argument("--stage", default="post-run",
                    choices=("post-run", "upload-return"))
    a = ap.parse_args()
    run = a.run
    sram = os.path.join(run, "smc-after.bin")
    state = os.path.join(run, "smc-after.json")
    if not os.path.exists(sram):
        print("no smc-after.bin in %s: the SRAM read did not land" % run, file=sys.stderr)
        return 2
    blob = open(sram, "rb").read()
    if len(blob) < LOAD_BYTES:
        print("smc-after.bin is %d bytes, shorter than the descriptor's %d" % (len(blob), LOAD_BYTES),
              file=sys.stderr)
        return 2
    open(os.path.join(run, "smc-sram.bin"), "wb").write(blob[:LOAD_BYTES])
    w = {"stage": a.stage}
    live = os.path.join(run, "smc-state-live.json")
    if os.path.exists(live):
        state = live
    if os.path.exists(state):
        st = json.load(open(state))
        w["fw"] = st.get("smc_firmware")
        w["clock_on"] = st.get("smc_clock_on")
        w["pc"] = st.get("smc_pc_c")
        w["pc_moving"] = st.get("smc_pc_moving")
    if a.flags is not None:
        w["flags"] = a.flags
    if a.event_signaled is not None:
        w["debug_arm"] = True
        w["event_signaled"] = bool(a.event_signaled)
    json.dump(w, open(os.path.join(run, "smc-witness.json"), "w"), indent=1)
    lines = []
    for name in sorted(os.listdir(run)):
        if name.endswith(".log") and ("kd" in name or "assert" in name):
            try:
                text = open(os.path.join(run, name), errors="replace").read()
            except OSError:
                continue
            for m in ASSERT.finditer(text):
                lines.append(m.group(0).strip())
    open(os.path.join(run, "asserts.txt"), "w").write("\n".join(lines) + ("\n" if lines else ""))
    print("witness written: %s (flags=%r, fw=%r, %d assert line(s))"
          % (run, w.get("flags"), w.get("fw"), len(lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
