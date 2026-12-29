#!/usr/bin/env python3
"""q1_evidence.py - build a held-dump boot's Q1 witnesses from its own files.

`smc-load-verdict.py` grades three files: `smc-witness.json`, `smc-load-evidence.json` and
`asserts.txt`. The December boots had the runtime descriptor from a debugger break, which costs the
boot it is taken in. A boot launched with DUMP_AT_HOLD=1 carries `pass-dump.elf`, so the descriptor
is read out of the driver's own mapped image there, in the same boot the verdict grades.

  descriptor   module base from `modules.txt`, plus the descriptor's RVA, through the dump's page
               tables: count, load address, size, source pointer (relocated, so it names the slot)
  emulation    `emulation-gate.py`'s smc-copy check on the candidate the channel manifest names,
               and the candidate's source region hashed against the Hawaii ucode
  state        `smc-state-live.json`, `hawaii_cfg_reset.py probe` taken after the guest ended and
               before anything else touched the card; FIRMWARE_FLAGS is word 0x3F800 of
               `smc-after.bin`

Usage: q1_evidence.py <run-dir> --candidate <driver.sys>
       Exit 0 the witnesses are written, 2 a source is missing or does not agree with itself.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import struct
import sys

RIG = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, RIG)
import emulate_dump  # noqa: E402

DESCRIPTOR_RVA = 0x33BF10        # VA 0x34BF10 at the image's 0x10000 base; file 0x339D10
SOURCE_RVA = 0x31C120            # VA 0x32C120; file 0x319F20
SRAM_BASE, FLAGS_AT = 0x20000, 0x3F800
RULING = ("dc 2026-12-14 (call/0053): the evidence chain; call/0066: the image itself, read as words")
ASSERT = re.compile(r"cislands_\w+\.c\[\d+\][^\\\n]*")


def gate():
    spec = importlib.util.spec_from_file_location("emulation_gate", os.path.join(RIG, "emulation-gate.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def module_base(modules_text, name="ati2mtag.sys"):
    for line in modules_text.splitlines():
        f = line.split()
        if len(f) >= 2 and f[1].lower() == name:
            return int(f[0], 16)
    return None


def parse_descriptor(raw, base):
    count, load, size, source = struct.unpack("<I4xIIQ", raw[:24])
    return {"count": count, "load": load, "size": size, "source": source,
            "source_rva": source - base}


def flags_of(sram):
    at = FLAGS_AT - SRAM_BASE
    return struct.unpack_from("<I", sram, at)[0] if len(sram) >= at + 4 else None


def witness_of(state, sram):
    s = state.get("smc") or state
    return {"fw": s.get("smc_firmware"), "clock_on": s.get("smc_clock_on"), "pc": s.get("smc_pc_c"),
            "pc_moving": s.get("smc_pc_moving"), "flags": flags_of(sram)}


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--candidate", required=True)
    a = ap.parse_args(argv[1:])

    def src(name):
        return os.path.join(a.run, name)

    try:
        base = module_base(open(src("modules.txt"), errors="replace").read())
        sram = open(src("smc-after.bin"), "rb").read()
        state = json.load(open(src("smc-state-live.json")))
        log = open(src("kdc-live.log"), errors="replace").read()
        image = open(a.candidate, "rb").read()
        if base is None:
            raise ValueError("modules.txt names no ati2mtag.sys")
        dump = emulate_dump.GuestDump(src("pass-dump.elf"))
        try:
            descriptor = parse_descriptor(dump.read_virt(base + DESCRIPTOR_RVA, 24), base)
            slot = dump.read_virt(base + SOURCE_RVA, descriptor["size"])
        finally:
            dump.close()
    except (OSError, ValueError, KeyError, struct.error, emulate_dump.DumpError) as e:
        print("input error: %s" % e, file=sys.stderr)
        return 2
    g = gate()
    try:
        g.check_smc_copy(image)
        equal, why = True, "emulation-gate.py smc-copy holds on this candidate"
    except g.Refused as e:
        equal, why = False, str(e)
    ucode = hashlib.sha256(g.smc_image(image)).hexdigest()
    evidence = {
        "ruling": RULING,
        "candidate_sha256": hashlib.sha256(image).hexdigest(),
        "descriptor": descriptor,
        "descriptor_witness": "this run's pass-dump.elf, ati2mtag+%#x" % DESCRIPTOR_RVA,
        "slot_in_memory_sha256": hashlib.sha256(slot).hexdigest(),
        "emulation": {"equal": equal, "ucode_sha256": ucode, "witness": why}}
    witness = witness_of(state, sram)
    asserts = ASSERT.findall(log)
    json.dump(evidence, open(src("smc-load-evidence.json"), "w"), indent=1)
    json.dump(witness, open(src("smc-witness.json"), "w"), indent=1)
    open(src("asserts.txt"), "w").write("".join(l + "\n" for l in asserts))
    print(json.dumps({"witness": witness, "evidence": evidence, "assert_lines": len(asserts)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
