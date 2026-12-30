#!/usr/bin/env python3
"""compose_hawaii_ladder.py - the superset's last rungs, on the reworked candidates.

The ladder is a chain in which each manifest is cut on the image before it:

  smc-routing -> hawaii-mc -> evv-reader -> hawaii-powertune -> hawaii-superset
    -> hawaii-link -> hawaii-tiling

The first three have their own manifests (call/0064, call/0067, call/0065). This builds the last four.
The first three of those are the items the recorded row carried, unchanged in what they do:

  hawaii-powertune   the Hawaii powertune select (powertune_stub.py) in its own section
  hawaii-superset    the two vddci dependency compares not carried (JZ -> JMP)
  hawaii-link        the PCIe level mask is not sent (JNE -> JMP), as Linux does on this family
  hawaii-tiling      the memory-bank table reaches the card: three edits of the base are undone, and the
                     peer's PA_SC_RASTER_CONFIG_1 goes to its x64 field

`compose_superset.py` stays as the builder of the recorded attribution row. Its rungs carry the
0x79 bound and the leakage stub that never ran, and the emulation gate refuses them.

Usage: compose_hawaii_ladder.py
Writes fixtures/graft/manifest-<rung>.json and .expect.json, and work/candidates/<rung>.sys.
"""
import hashlib
import json
import os
import struct

import compose_superset
import graft
import powertune_stub

RIG = os.path.dirname(os.path.abspath(__file__))
GRAFT = os.path.join(RIG, "fixtures", "graft")
CANDIDATES = os.path.join(RIG, "work", "candidates")
BASE = os.path.join(CANDIDATES, "evv-reader.sys")
DONOR = "donor-ptstub-hawaii.bin"


def powertune(base):
    _pe, _n, opt, _so, _fa, align, _h, _si, sections = graft._pe_layout(base)
    end = max(va + max(vsz, rsz) for _name, va, vsz, _ro, rsz in sections)
    va = struct.unpack_from("<Q", base, opt + 24)[0] + graft.align_up(end, align)
    blob = powertune_stub.build(va)[0]
    site = compose_superset.JMP_SITE
    jump = b"\xe9" + struct.pack("<i", va - (site + 0x10A00 + 5))
    return [{"op": "patch", "at": hex(site), "bytes": jump.hex(),
             "note": "PhwCIslands_InitializePowerTuneDefaults: the DID select -> .ptstub"},
            {"op": "add-section", "name": ".ptstub", "donor": DONOR, "donor_at": 0,
             "size": len(blob)}], {DONOR: blob}


def thermal(_base):
    return [{"op": "patch", "at": site, "bytes": "eb",
             "note": "a single-entry vddci table need not equal the VBIOS boot level"}
            for site in compose_superset.THERMAL_SITES], {}



def link(_base):
    # FUN_0010deac's own skip, taken when its PCIe key at priv+0x1674 is disabled, always taken.
    return [{"op": "patch", "at": "0xFD543", "bytes": "eb",
             "note": "PPSMC_MSG_PCIeDPM_SetEnabledMask: this SMC does not answer it"}], {}


def tiling(_base):
    # The base put the peer's 0x2E at descriptor +0x84, the upper half of the bank table's pointer (+0x80).
    # It then replaced the table with an empty one and jumped over the walk that reads it, so nothing
    # programmed GB_MACROTILE_MODE. The field is +0x90: FUN_000a5fd4 copies it to the register's value.
    return [{"op": "patch", "at": "0x226D84", "bytes": "00", "note": "the bank table's pointer, as shipped"},
            {"op": "patch", "at": "0x226D90", "bytes": "2e", "note": "PA_SC_RASTER_CONFIG_1, its x64 field"},
            {"op": "patch", "at": "0x8E89B", "bytes": "8b80800000", "note": "the accessor reads the pointer"},
            {"op": "patch", "at": "0x8EDF3", "bytes": "74", "note": "the walk over the table runs"}], {}


def lanes(_base):
    # PhwCIslands_SetupDefaultPcieTables fills six levels from the ROM's range, 2.5 GT/s x1 to 8 GT/s x16. This
    # SMC takes the link down to x1 and never raises it. Linux gives every level of this family the top speed
    # and the width the card booted with (smu7_setup_default_pcie_table). The same, with the driver's own
    # PP_R600_GetPCIeLaneWidth (0x1227E8). rsi is the hwmgr, rdi its private data.
    code = bytes.fromhex(
        "4889f1"                # mov rcx, rsi
        "e8234c0100"            # call PP_R600_GetPCIeLaneWidth       eax = lanes
        "0fb78f7c160000"        # movzx ecx, word [rdi+0x167c]        the ROM's top speed
        "488d97cc000000"        # lea rdx, [rdi+0xcc]                 level 0: {enabled, speed, lanes}
        "41b806000000"          # mov r8d, 6
        "c60201" "894a04" "894208" "4883c20c" "41ffc8" "75ee"
        "e993000000")           # jmp 0x10DC83                        the count, as shipped
    return [{"op": "patch", "at": hex(0x10DBBD - 0x10A00), "bytes": code.hex(),
             "note": "PhwCIslands_SetupDefaultPcieTables: every level at the boot width"}], {}


RUNGS = (("hawaii-powertune", "The Hawaii powertune select, on evv-reader.", powertune),
         ("hawaii-superset", "The vddci dependency compares not carried, on hawaii-powertune.", thermal),
         ("hawaii-link", "The PCIe level mask is not sent to the SMC, on hawaii-superset.", link),
         ("hawaii-tiling", "The memory-bank table reaches the card, on hawaii-link.", tiling),
         ("hawaii-lanes", "Every PCIe level keeps the width the card booted with, on hawaii-tiling.", lanes))


def expectation(name, base, out, donors):
    pe = struct.unpack_from("<I", out, 0x3C)[0]
    checksum = range(pe + 88, pe + 92)
    moved = [i for i, (a, b) in enumerate(zip(base, out)) if a != b and i not in checksum]
    ranges = []
    for i in moved:
        if ranges and ranges[-1][1] == i:
            ranges[-1][1] = i + 1
        else:
            ranges.append([i, i + 1])
    return {"delta_id": name, "base_size": len(base), "base_sha256": hashlib.sha256(base).hexdigest(),
            "output_size": len(out), "output_sha256": hashlib.sha256(out).hexdigest(),
            "deployable": True, "changed_ranges": [[hex(a), hex(b)] for a, b in ranges],
            "changed_bytes": len(moved),
            "donors": {k: {"size": len(v), "sha256": hashlib.sha256(v).hexdigest()}
                       for k, v in donors.items()}}


def build():
    """[(name, manifest, expectation, image, donors)] in ladder order."""
    base, rungs = open(BASE, "rb").read(), []
    for name, text, ops_of in RUNGS:
        ops, donors = ops_of(base)
        manifest = {"description": text, "ops": ops + [{"op": "pe-checksum"}]}
        out = bytes(graft.apply_manifest(base, manifest, donors))
        rungs.append((name, manifest, expectation(name, base, out, donors), out, donors))
        base = out
    return rungs


def main():
    for name, manifest, expect, out, donors in build():
        for path, record in (("manifest-%s.json" % name, manifest),
                             ("manifest-%s.expect.json" % name, expect)):
            with open(os.path.join(GRAFT, path), "w") as f:
                f.write(json.dumps(record, indent=1) + "\n")
        for donor, blob in donors.items():
            open(os.path.join(GRAFT, donor), "wb").write(blob)
        open(os.path.join(CANDIDATES, name + ".sys"), "wb").write(out)
        print("%s: %d bytes, sha256 %s" % (name, len(out), expect["output_sha256"]))


if __name__ == "__main__":
    main()
