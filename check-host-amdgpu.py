#!/usr/bin/env python3
"""Judge the host amdgpu control: does amdgpu's CP ring test pass on the card outside the VM?

The evidence is host-amdgpu-control.sh's transcript. The check requires: the card started on
vfio-pci; amdgpu was loaded with cik_support=1; the driver took the card; the journal names the IP
block order with gfx before smu, so the ring test ran before the SMC block could start; and the
transcript ends with `restore: reboot owed`, the card left without a driver. Then it names the
outcome:

- working: "Initialized amdgpu" is in the journal and no ring-test failure is;
- failed: the ring-test failure or the GFX hw_init failure is in the journal.

Anything else fails, because a log that shows neither does not answer the question. The SMC state
before the bind, the SMC state and the ME RAM readback after a failed init, and any DMAR fault for
the card are reported.

Usage: check-host-amdgpu.py <evidence.txt>
"""
import re
import sys


def main(argv):
    if len(argv) != 2:
        print("usage: check-host-amdgpu.py <evidence.txt>", file=sys.stderr)
        return 2
    text = open(argv[1], "rb").read().decode("utf-8", "replace")
    ok = True

    def need(needle, why):
        nonlocal ok
        if needle not in text:
            print("FAIL %s (%s)" % (why, needle))
            ok = False

    need("driver before: vfio-pci", "the card did not start on vfio-pci")
    need("amdgpu loaded with cik_support=1", "amdgpu was not loaded with the CIK parameter")
    need("restore: reboot owed", "the transcript does not end with the reboot restore")

    # A probe that fails can leave the card unbound before any state line names the driver, so the
    # card counts as held when the journal shows amdgpu's own probe of it.
    probed = re.search(r"^journal .*amdgpu 0000:02:00\.0: initializing kernel modesetting", text, re.M)
    if not re.search(r"^driver now: amdgpu$", text, re.M) and not probed:
        print("FAIL the evidence shows neither amdgpu holding the card nor amdgpu probing it")
        ok = False
    if not ok:
        return 1

    blocks = [(int(m.group(1)), m.group(2)) for m in
              re.finditer(r"detected ip block number (\d+) <([^>]+)>", text)]
    if not blocks:
        print("FAIL no IP block order in the journal: the run is not the amdgpu init")
        return 1
    order = " ".join(name for _, name in sorted(blocks))
    print("ip block order: %s" % order)
    gfx = [n for n, name in blocks if name.startswith("gfx_")]
    smu = [n for n, name in blocks if name.startswith("smu_")]
    if not gfx or not smu:
        print("FAIL the block order names no gfx or no smu block")
        return 1
    if min(gfx) > min(smu):
        print("FAIL gfx (%d) does not precede smu (%d): this is not the init order this kernel runs"
              % (min(gfx), min(smu)))
        return 1
    print("ring test before the SMC block: gfx at %d, smu at %d" % (min(gfx), min(smu)))

    for line in text.splitlines():
        if line.startswith("smc "):
            print("smc: %s" % line)
        if line.startswith("me_ram 0 "):
            print("me ram dword 0: %s" % line.split()[2])
        if "DMAR" in line and "02:00.0" in line:
            print("iommu fault: %s" % line[:160])

    failed = [l for l in text.splitlines()
              if "ring gfx test failed" in l or "hw_init of IP block <gfx_v7_0> failed" in l
              or "probe with driver amdgpu failed with error" in l]
    working = [l for l in text.splitlines() if "Initialized amdgpu" in l]
    if failed:
        print("outcome: failed. amdgpu's GFX init failed on the host where radeon passed it.")
        for line in failed[:2]:
            print("  " + line.strip()[:160])
        return 0
    if working:
        print("outcome: working. amdgpu's ring test passed on the host.")
        return 0
    print("FAIL the journal names neither a ring-test failure nor an initialized amdgpu")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
