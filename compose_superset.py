#!/usr/bin/env python3
"""compose_superset.py - the ladder's rungs and the composed candidate.

The plan asks for "one manifest per item and one composed candidate", and for the cumulative ladder
in the peer's order. This builds the cumulative rungs from the same base every item was cut against:

  rung 1  the SMC load delta (two guard bounds, the descriptor fill)
  rung 2  + the Hawaii powertune select (stub .ptstub at the first free section)
  rung 3  + the vddc-leakage/EVV table fill (stub .lkstub at the next page)
  rung 4  + the vddci dependency compares not carried (two JZ->JMP)  == the superset candidate

The two added sections land at deterministic RVAs: `.ptstub` at 0x87C000 (the first free slot after
.reloc), `.lkstub` at the next page, 0x87D000. The stubs are RIP-relative and built at their
preferred VAs (image base + RVA) - the lesson the CI-device-id emulation taught.

Usage: compose_superset.py [1..4]   (default 4, the superset)
Outputs fixtures/graft/manifest-ladder-rN.json + .expect.json (rung 4 also as the superset) and
work/candidates/ladder-rN.sys (rung 4 also as superset.sys).
"""
import hashlib
import json
import os
import struct
import sys

import graft
import leakage_stub
import powertune_stub

RIG = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
JMP_SITE = 0x119D4F           # the powertune select's `sub eax,0x6640`
CALL_SITE = leakage_stub.FILL_CALL_FILE      # 0xEEC03
THERMAL_SITES = ("0xF8497", "0xF84D9")


def build(through):
    base = open(BASE, "rb").read()
    smc = json.load(open(os.path.join(RIG, "fixtures", "graft", "manifest-smc-load.json")))
    ops = [op for op in smc["ops"] if op["op"] != "pe-checksum"]

    _pe, _n, opt, _so, _fa, sect_align, _h, _si, sections = graft._pe_layout(base)
    img_base = struct.unpack_from("<Q", base, opt + 24)[0]
    rva1 = graft.align_up(max(va + max(vsz, rsz) for _n2, va, vsz, _ro, rsz in sections), sect_align)
    stub1_va = img_base + rva1
    blob1, _t, _b = powertune_stub.build(stub1_va)
    rva2 = graft.align_up(rva1 + len(blob1), sect_align)
    stub2_va = img_base + rva2
    blob2 = leakage_stub.build(stub2_va)
    open(os.path.join(RIG, "fixtures", "graft", "donor-ptstub.bin"), "wb").write(blob1)
    open(os.path.join(RIG, "fixtures", "graft", "donor-leakstub.bin"), "wb").write(blob2)

    if through >= 2:
        rel = stub1_va - (JMP_SITE + 0x10A00 + 5)
        ops.append({"op": "patch", "at": hex(JMP_SITE), "bytes": (b"\xe9" + struct.pack("<i", rel)).hex()})
        ops.append({"op": "add-section", "name": ".ptstub", "donor": "donor-ptstub.bin",
                    "donor_at": 0, "size": len(blob1)})
    if through >= 3:
        rel = stub2_va - (CALL_SITE + 0x10A00 + 5)
        ops.append({"op": "patch", "at": hex(CALL_SITE), "bytes": (b"\xe8" + struct.pack("<i", rel)).hex()})
        ops.append({"op": "add-section", "name": ".lkstub", "donor": "donor-leakstub.bin",
                    "donor_at": 0, "size": len(blob2)})
    if through >= 4:
        for site in THERMAL_SITES:
            ops.append({"op": "patch", "at": site, "bytes": "eb"})
    ops.append({"op": "pe-checksum"})

    donors = {"hawaii_smc.bin": open(os.path.join(RIG, "fixtures", "graft", "hawaii_smc.bin"), "rb").read(),
              "donor-ptstub.bin": blob1, "donor-leakstub.bin": blob2}
    out = graft.apply_manifest(base, _with_ops(smc, ops), donors)

    cks = set(range(opt + 64, opt + 68))
    ranges = []
    i = 0
    n = min(len(base), len(out))
    while i < n:
        if base[i] != out[i] and i not in cks:
            j = i
            while j < n and base[j] != out[j] and j not in cks:
                j += 1
            ranges.append([hex(i), hex(j)])
            i = j
        else:
            i += 1
    exp = {"delta_id": "ladder-r%d" % through,
           "base_size": len(base), "base_sha256": hashlib.sha256(base).hexdigest(),
           "output_size": len(out), "output_sha256": hashlib.sha256(out).hexdigest(),
           "deployable": True, "changed_ranges": ranges,
           "donors": {k: {"size": len(v), "sha256": hashlib.sha256(v).hexdigest()}
                      for k, v in donors.items()}}
    manifest = {"delta_id": "ladder-r%d" % through,
                "route": "cumulative ladder through item %d: %s" % (
                    through, "SMC load, powertune select, leakage/EVV fill, thermal compares"
                    if through == 4 else "prefix of the same order"),
                "ops": ops}
    return manifest, exp, out


def _with_ops(smc, ops):
    return {"delta_id": smc.get("delta_id", "smc-load"), "ops": ops}


def main(through=4):
    manifest, exp, out = build(through)
    suffix = "superset" if through == 4 else "ladder-r%d" % through
    mpath = os.path.join(RIG, "fixtures", "graft", "manifest-%s.json" % suffix)
    epath = os.path.join(RIG, "fixtures", "graft", "manifest-%s.expect.json" % suffix)
    opath = os.path.join(RIG, "work", "candidates", "%s.sys" % suffix)
    json.dump(manifest, open(mpath, "w"), indent=1)
    json.dump(exp, open(epath, "w"), indent=1)
    os.makedirs(os.path.dirname(opath), exist_ok=True)
    open(opath, "wb").write(out)
    print("%s: %d bytes, sha256 %s" % (suffix, len(out), hashlib.sha256(out).hexdigest()))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 4)
