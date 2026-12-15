#!/usr/bin/env python3
"""compose_superset.py - one driver carrying every ported delta.

The plan asks for "one manifest per item and one composed candidate". This composes the four items
that are cut, in the order their sites require:

  1. the SMC load delta (two guard bounds, the descriptor fill)   - manifest-smc-load.json
  2. the Hawaii powertune select (stub in a new section)          - manifest-ci-did-switch.json
  3. the vddc-leakage/EVV table fill (stub in a second section)   - manifest-leakage-id.json
  4. the vddci dependency compares not carried (two JZ->JMP)      - manifest-thermal-deps.json

The two added sections land at deterministic RVAs: `.ptstub` at 0x87C000 (the first free slot after
.reloc), `.lkstub` at the next page, 0x87D000. The stubs are RIP-relative and built at their
preferred VAs (image base + RVA), which is the lesson the CI-device-id emulation taught.

Outputs `fixtures/graft/manifest-superset.json` and its expectation, and
`work/candidates/superset.sys`.
"""
import hashlib
import json
import os
import struct

import graft
import leakage_stub
import powertune_stub

RIG = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
OUT = os.path.join(RIG, "work", "candidates", "superset.sys")
MANIFEST = os.path.join(RIG, "fixtures", "graft", "manifest-superset.json")
EXPECT = os.path.join(RIG, "fixtures", "graft", "manifest-superset.expect.json")


def main():
    base = open(BASE, "rb").read()
    smc = json.load(open(os.path.join(RIG, "fixtures", "graft", "manifest-smc-load.json")))
    smc_ops = [op for op in smc["ops"] if op["op"] != "pe-checksum"]

    # section placement: graft aligns the new VA after the last section's end
    _pe, _n, opt, _so, _fa, sect_align, _h, _si, sections = graft._pe_layout(base)
    img_base = struct.unpack_from("<Q", base, opt + 24)[0]
    rva1 = graft.align_up(max(va + max(vsz, rsz) for _n2, va, vsz, _ro, rsz in sections), sect_align)
    stub1_va = img_base + rva1
    blob1, _tables, _blocks = powertune_stub.build(stub1_va)
    rva2 = graft.align_up(rva1 + len(blob1), sect_align)
    stub2_va = img_base + rva2
    blob2 = leakage_stub.build(stub2_va)

    open(os.path.join(RIG, "fixtures", "graft", "donor-ptstub.bin"), "wb").write(blob1)
    open(os.path.join(RIG, "fixtures", "graft", "donor-leakstub.bin"), "wb").write(blob2)

    jmp_site = 0x119D4F
    call_site = leakage_stub.FILL_CALL_FILE
    ops = list(smc_ops)
    ops.append({"op": "patch", "at": hex(jmp_site),
                "bytes": (b"\xe9" + struct.pack("<i", stub1_va - (jmp_site + 0x10A00 + 5))).hex()})
    ops.append({"op": "add-section", "name": ".ptstub", "donor": "donor-ptstub.bin",
                "donor_at": 0, "size": len(blob1)})
    ops.append({"op": "patch", "at": hex(call_site),
                "bytes": (b"\xe8" + struct.pack("<i", stub2_va - (call_site + 0x10A00 + 5))).hex()})
    ops.append({"op": "add-section", "name": ".lkstub", "donor": "donor-leakstub.bin",
                "donor_at": 0, "size": len(blob2)})
    ops.append({"op": "patch", "at": "0xF8497", "bytes": "eb"})
    ops.append({"op": "patch", "at": "0xF84D9", "bytes": "eb"})
    ops.append({"op": "pe-checksum"})

    manifest = {"delta_id": "superset",
                "route": "the four ported items composed: SMC load, Hawaii powertune select, "
                         "vddc-leakage/EVV fill, vddci dependency compares not carried",
                "ops": ops}
    json.dump(manifest, open(MANIFEST, "w"), indent=1)

    donors = {"hawaii_smc.bin": open(os.path.join(RIG, "fixtures", "graft", "hawaii_smc.bin"), "rb").read(),
              "donor-ptstub.bin": blob1, "donor-leakstub.bin": blob2}
    out = graft.apply_manifest(base, manifest, donors)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "wb").write(out)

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
    exp = {"delta_id": "superset", "base_size": len(base),
           "base_sha256": hashlib.sha256(base).hexdigest(),
           "output_size": len(out), "output_sha256": hashlib.sha256(out).hexdigest(),
           "deployable": True, "changed_ranges": ranges,
           "donors": {name: {"size": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
                      for name, blob in donors.items()}}
    json.dump(exp, open(EXPECT, "w"), indent=1)
    print("sections: .ptstub at %#x (%d bytes), .lkstub at %#x (%d bytes)" %
          (stub1_va, len(blob1), stub2_va, len(blob2)))
    print("superset: %d bytes, sha256 %s" % (len(out), hashlib.sha256(out).hexdigest()))


if __name__ == "__main__":
    main()
