"""What each reworked rung adds to the code that runs (plan/0012#the-item-ladder-channels).

Each rung is driven beside its parent through the function it changes, with the same inputs and the
coverage hooks on. The block difference is written to work/maps and every block it adds is
accounted for: either the block is the rung's own bytes, or it is unchanged driver code that the
parent did not reach on this card's inputs. The second kind is pinned by address, so a rung that
starts reaching anything else fails here.

Skipped, never faked, when a candidate is not on this machine.
"""
import json
import os
import struct
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path[:0] = [RIG, os.path.join(RIG, "tests")]
import emulate
import graft
import test_evv_reader as evv
import test_hawaii_ladder as late
import test_hawaii_mc as mc
import test_smc_routing as smc

MAPS = os.path.join(RIG, "work", "maps")
S = emulate.SCRATCH_BASE


def drive_smc(image):
    h = emulate.Harness(image)
    h.bind_imports()
    a = smc.hwmgr(h, 0x28)
    import unicorn.x86_const as xc
    h.uc.reg_write(xc.UC_X86_REG_RBX, a)
    h.uc.reg_write(xc.UC_X86_REG_RDI, a)
    h.call_function(smc.SMC_GUARD, stop_at=(smc.SMC_CALL, smc.SMC_FAIL))


def drive_mc(image):
    mc.run_task(image, 0x28)


def drive_evv(image):
    h = evv.setup(image)
    h.stub_function(evv.ATOM_EXEC, lambda uc: 0)
    h.call_function(evv.READER, rcx=evv.HWMGR)


def drive_powertune(image):
    h, _calls = late.harness(image)
    h.write_bytes(S + 4, struct.pack("<I", 0x67B0))
    h.write_bytes(S + 0x1F0, struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF))
    h.call_function(h.va_of_file(late.PT_ENTRY), rcx=S, stop_at=(h.va_of_file(late.PT_AFTER_END),))


def drive_thermal(image):
    h, _calls = late.harness(image)
    h.stub_function(0xD52B0, lambda uc: 0)
    h.stub_function(0x1084D4, lambda uc: S + 0x3000)
    h.stub_function(0xE7A10, lambda uc: 1)
    h.write_bytes(S + 0x70, struct.pack("<Q", S + 0x4000))
    h.write_bytes(S + 0x4000, struct.pack("<III", 1, 0x1234, 0x567))
    h.call_function(h.va_of_file(late.TH_ENTRY), rcx=S, rdx=0, r8=S + 0x5000,
                    stop_at=(h.va_of_file(late.TH_STOP),))



def drive_masks(image):
    late.upload_masks(image)


def drive_tiling(image):
    late.tiling_writes(image)


def drive_lanes(image):
    late.pcie_levels(image, 8)


def drive_fan(image):
    for function in late.FAN_STARTS:
        late.fan_start(image, function)


# The driver's own loop that writes the bank table. The parent's empty table never entered it.
BANK_TABLE_LOOP = {0xBFE89, 0xBFE9B}
# The driver's own reader of the current link width, and the count store the patch jumps back to.
BOOT_WIDTH = {0x1227E8, 0x10DC83}
# The driver's own memory-controller writer and the two register helpers it calls. The parent's guard
# turned this card away before them.
MC_WRITER = {0xE83B0, 0xE8444, 0x10F63C, 0x10F675, 0x10F67F, 0x10F6C8, 0x10F6D5, 0x10F766,
             0x10F77D, 0x10F78E, 0x10F79D, 0x10F7A9, 0x10F7C0, 0x10F7D1, 0x10F7DC, 0x10F7EB,
             0x10F7F3, 0x10F805, 0x10F80D, 0x10F81E, 0x10F82F, 0x10F840, 0x10F858, 0x10F86B,
             0x10F896, 0x10F922, 0x10F964}
# The upload call after the SMC guard's compare.
SMC_ACCEPT = {0x10B111}

RUNGS = {   # rung: (parent image, its driver, unchanged blocks the parent did not reach)
    "smc-routing": ("work/stageE/ati2mtag-s5_accessor_blob.sys", drive_smc, SMC_ACCEPT),
    "hawaii-mc": ("work/candidates/smc-routing.sys", drive_mc, MC_WRITER),
    "evv-reader": ("work/candidates/hawaii-mc.sys", drive_evv, set()),
    "hawaii-powertune": ("work/candidates/evv-reader.sys", drive_powertune, set()),
    "hawaii-superset": ("work/candidates/hawaii-powertune.sys", drive_thermal, set()),
    "hawaii-link": ("work/candidates/hawaii-superset.sys", drive_masks, set()),
    "hawaii-tiling": ("work/candidates/hawaii-link.sys", drive_tiling, BANK_TABLE_LOOP),
    "hawaii-lanes": ("work/candidates/hawaii-tiling.sys", drive_lanes, BOOT_WIDTH),
    "hawaii-fan": ("work/candidates/hawaii-lanes.sys", drive_fan, {0xE83B0}),      # the driver's own register write
}


def covered(monkeypatch, image, drive, out):
    made = []
    real = emulate.Harness

    def recording(*a, **k):
        k["coverage"] = True
        made.append(real(*a, **k))
        return made[-1]

    monkeypatch.setattr(emulate, "Harness", recording)
    drive(image)
    monkeypatch.setattr(emulate, "Harness", real)
    made[-1].write_coverage(out)
    return made[-1]


def own_spans(h, manifest, image):
    spans = [(h.va_of_file(int(o["at"], 16)), len(bytes.fromhex(o["bytes"])))
             for o in manifest["ops"] if o["op"] == "patch" and 0x600 <= int(o["at"], 16)
             and any(ro <= int(o["at"], 16) < ro + rsz for name, _va, _v, ro, rsz in graft._pe_layout(image)[8]
                     if name in (".text", ".ptstub"))]
    added = [o["name"] for o in manifest["ops"] if o["op"] == "add-section"]
    base = struct.unpack_from("<Q", image, graft._pe_layout(image)[2] + 24)[0]
    for name, va, vsz, _ro, rsz in graft._pe_layout(image)[8]:
        if name in added:
            spans.append((base + va, max(vsz, rsz)))
    return spans


@pytest.mark.parametrize("rung", list(RUNGS))
def test_every_block_a_rung_adds_is_accounted_for(rung, monkeypatch):
    parent, drive, reached = RUNGS[rung]
    images = []
    for path in (parent, "work/candidates/%s.sys" % rung):
        path = os.path.join(RIG, path)
        if not os.path.exists(path):
            pytest.skip("%s is not on this machine; nothing is faked" % path)
        images.append(open(path, "rb").read())
    os.makedirs(MAPS, exist_ok=True)
    outs = [os.path.join(MAPS, "coverage-rung-%s-%s.tsv" % (rung, w)) for w in ("parent", "rung")]
    covered(monkeypatch, images[0], drive, outs[0])
    h = covered(monkeypatch, images[1], drive, outs[1])
    diff = emulate.diff_coverage(*outs)
    with open(os.path.join(MAPS, "coverage-rung-%s.diff" % rung), "w") as f:
        f.write(emulate.coverage_diff_text(diff))
    manifest = json.load(open(os.path.join(RIG, "fixtures", "graft", "manifest-%s.json" % rung)))
    spans = own_spans(h, manifest, images[1])
    added = set(diff["blocks_added"])
    own = {b for b in added if any(a <= b < a + n for a, n in spans)}
    # hawaii-superset adds nothing: its two jumps only skip the assert blocks its parent ran.
    assert added or diff["blocks_removed"], "the rung changes nothing that runs"
    assert added - own == reached, sorted(map(hex, added - own))
