"""The superset rebuilt on the reworked candidates (plan/0012#the-superset-candidate)."""
import glob
import json
import os
import struct
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import compose_hawaii_ladder as ladder
import emulate
import graft

GRAFT = os.path.join(RIG, "fixtures", "graft")
PT_ENTRY, PT_AFTER, PT_AFTER_END = 0x119D3C, 0x119DE3, 0x119E13
TH_ENTRY, TH_STOP = 0xF840C, 0xF8509
PRINTER = 0xDA694
S = emulate.SCRATCH_BASE

pytestmark = pytest.mark.skipif(not os.path.exists(ladder.BASE),
                                reason="evv-reader.sys is not built on this machine")


@pytest.fixture(scope="module")
def rungs():
    return {name: (manifest, expect, out) for name, manifest, expect, out, _d in ladder.build()}


@pytest.fixture(scope="module")
def superset(rungs):
    return rungs["hawaii-superset"][2]


def harness(image):
    h = emulate.Harness(image)
    h.bind_imports()
    calls = []
    h.stub_function(PRINTER, lambda uc: calls.append(1) or 0)
    h.write_bytes(S, bytes(0x1000))
    h.write_bytes(S + 0x40, struct.pack("<QQ", S + 0x800, S + 0x1000))
    return h, calls


@pytest.mark.parametrize("name", [r[0] for r in ladder.RUNGS])
def test_each_rung_rederives_to_its_committed_record(rungs, name):
    manifest, expect, _out = rungs[name]
    g = os.path.join(RIG, "fixtures", "graft")
    assert json.load(open(os.path.join(g, "manifest-%s.json" % name))) == manifest
    assert json.load(open(os.path.join(g, "manifest-%s.expect.json" % name))) == expect


def test_the_new_section_follows_the_mc_data(superset):
    names = [s[0] for s in graft._pe_layout(superset)[8]]
    assert names[-2:] == [".mchwi", ".ptstub"] and ".lkstub" not in names


def test_the_evv_reader_survives_the_later_rungs(superset):
    body = open(ladder.BASE, "rb").read()[0xF8203:0xF82BF]
    assert superset[0xF8203:0xF82BF] == body


def upload_masks(image):
    """The level-mask upload on this card's dump values: (return value, messages sent)."""
    import unicorn.x86_const as xc
    h, calls = harness(image)
    h.write_bytes(S + 0x48, struct.pack("<Q", S + 0x1000))
    h.write_bytes(S + 0x1000 + 0x165C, struct.pack("<III", 0xFF, 0x2, 0x15))
    sent = []
    h.stub_function(0xE83B0, lambda uc: 1)
    h.stub_function(0x12BAD4, lambda uc: sent.append(h.uc.reg_read(xc.UC_X86_REG_RDX) & 0xFFFF) or 1)
    h.stub_function(0x10DDB0, lambda uc: 1)
    r = h.call_function(0x10DEAC, rcx=S)
    assert r["reason"] == "returned" and calls == []
    return r["regs"]["RAX"], sent


def test_the_pcie_level_mask_is_never_sent(rungs):
    """radeon's ci_upload_dpm_level_enable_mask compiles this message out, amdgpu's smu7 has none."""
    assert upload_masks(rungs["hawaii-superset"][2]) == (1, [0x145, 0x146, 0x167])
    assert upload_masks(rungs["hawaii-link"][2]) == (1, [0x145, 0x146])


def tiling_writes(image):
    """The driver's own tiling setup on the card's descriptor: the registers it writes, in dword offsets."""
    import unicorn.x86_const as xc
    h, _calls = harness(image)
    h.write_bytes(S + 0x308, struct.pack("<Q", S + 0x400))
    h.write_bytes(S + 0x418, struct.pack("<Q", S + 0x500))
    h.write_bytes(S + 0x500, struct.pack("<Q", h.va_of_file(0x226D00)))
    wrote = {}
    h.stub_function(0xBC464, lambda uc: 1)
    h.stub_function(0x97FE4, lambda uc: wrote.__setitem__(
        uc.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF, uc.reg_read(xc.UC_X86_REG_R8) & 0xFFFFFFFF) or 0)
    r = h.call_function(0xBFE20, rcx=S, stop_at=(0xBFEA5,))
    assert r["reason"] == "stopped_at"
    return wrote


def test_the_bank_table_reaches_the_card(rungs):
    """On 2026-12-30 GB_MACROTILE_MODE0..15 held power-on noise, different on each shader engine."""
    stock = struct.unpack_from("<16I", rungs["hawaii-link"][2], 0x226730)
    for name, want in (("hawaii-link", {}), ("hawaii-tiling", {0x2664 + i: v for i, v in enumerate(stock)})):
        wrote = tiling_writes(rungs[name][2])
        assert [k for k in wrote if 0x2644 <= k < 0x2664] == list(range(0x2644, 0x2664)), name
        assert {k: v for k, v in wrote.items() if k >= 0x2664} == want, name


def pcie_levels(image, boot_lanes):
    """PhwCIslands_SetupDefaultPcieTables on this ROM's ranges: [(enabled, speed, lanes)], and the count."""
    h, calls = harness(image)
    h.write_bytes(S + 0x48, struct.pack("<Q", S + 0x1000))
    h.write_bytes(S + 0x1000 + 0x167C, struct.pack("<8H", 2, 0, 16, 1, 2, 0, 16, 1) + struct.pack("<II", 1, 1))
    h.stub_function(0x1227E8, lambda uc: boot_lanes)
    h.stub_function(0x10D7F4, lambda uc: 1)
    for at in (0x68, 0x78, 0xD0):                   # one-entry clock and voltage tables
        h.write_bytes(S + at, struct.pack("<Q", S + 0x4000))
    h.write_bytes(S + 0x4000, struct.pack("<III", 1, 30000, 968))
    h.stub_function(0xD52B0, lambda uc: 0)
    r = h.call_function(0x10D868, rcx=S, stop_at=(0x10DC8D,))
    assert r["reason"] == "stopped_at" and calls == []
    raw = bytes(h.uc.mem_read(S + 0x1000 + 0xC8, 4 + 6 * 12))
    return struct.unpack_from("<I", raw)[0], [(raw[4 + 12 * i],) + struct.unpack_from("<II", raw, 8 + 12 * i)
                                              for i in range(6)]


def test_every_pcie_level_keeps_the_boot_width(rungs):
    """Boot 123 (2026-12-30): 3DMark06 ran at 100% load on a 2.5 GT/s x1 link, in a slot of 8 lanes."""
    assert pcie_levels(rungs["hawaii-tiling"][2], 8) == (
        6, [(1, 0, 1), (1, 0, 1), (1, 0, 16), (1, 0, 16), (1, 2, 16), (1, 2, 16)])
    assert pcie_levels(rungs["hawaii-lanes"][2], 8) == (6, [(1, 2, 8)] * 6)


FAN_STARTS = (0x11AA28, 0x11AFAC)


def fan_start(image, function):
    """What one of the driver's two fan starts sends: register writes as (dword offset, value), and messages."""
    import unicorn.x86_const as xc
    h, calls = harness(image)
    h.write_bytes(S + 0x1EC, struct.pack("<I", 1 << 30))            # the SMC runs the fan
    sent = []
    h.stub_function(0x11A7E4, lambda uc: 1)                         # the static PWM mode
    h.stub_function(0xE83B0, lambda uc: sent.append((uc.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF,
                                                     uc.reg_read(xc.UC_X86_REG_R8) & 0xFFFFFFFF)) or 1)
    h.stub_function(0x12BAD4, lambda uc: sent.append(uc.reg_read(xc.UC_X86_REG_RDX) & 0xFFFF) or 1)
    r = h.call_function(function, rcx=S)
    assert r["reason"] == "returned" and calls == [] and r["regs"]["RAX"] == 1
    return sent


@pytest.mark.parametrize("function", FAN_STARTS)
def test_the_fan_is_started_on_the_temperature_table(rungs, function):
    """Boot 123 (2026-12-30): 20% fan at 71 C, where the ROM's curve gives 37%."""
    assert fan_start(rungs["hawaii-lanes"][2], function) == [0x5B]
    assert fan_start(rungs["hawaii-fan"][2], function) == [(0xA4, 1), 0x5B]


def test_the_fan_helper_has_an_unwind_entry(rungs):
    """x64 finds a function's frame through .pdata, which is sorted, so the entry is the last one."""
    image = rungs["hawaii-fan"][2]
    _pe, _n, opt, *_rest, sections = graft._pe_layout(image)
    rva, size = struct.unpack_from("<II", image, opt + 112 + 24)
    raw = next(s[3] for s in sections if s[1] == rva)
    table = list(struct.iter_unpack("<III", image[raw:raw + size]))
    assert table == sorted(table)
    donor = next(e for e in table if e[0] == 0xFA3A8)
    start, end, unwind = table[-1]
    stub = next(s for s in sections if s[0] == ".ptstub")
    assert stub[1] < start < end == stub[1] + stub[2] and unwind == donor[2]
    at = stub[3] + start - stub[1]
    assert image[at:at + 6] == image[0xFA3A8 - 0xA00:0xFA3AE - 0xA00]


def test_the_misplaced_raster_value_is_moved_off_the_tables_pointer(rungs):
    """The peer's 32-bit offset 0x70 is 0x90 here. 0x84 is the upper half of the bank table's pointer."""
    image = rungs["hawaii-tiling"][2]
    pointer, = struct.unpack_from("<Q", image, 0x226D80)
    assert pointer == emulate.Harness(image).va_of_file(0x226770)
    assert struct.unpack_from("<I", image, 0x226D90)[0] == 0x2E
    # both functions the base had bent around the bad pointer read as AMD shipped them
    assert image[0x8E89A:0x8E8A1] == bytes.fromhex("488b8080000000") and image[0x8EDF3] == 0x74


@pytest.mark.parametrize("did", [0x67B0, 0x67B1, 0x67B9, 0x67BE])
def test_the_powertune_select_stores_hawaiis_table_and_runs_on(superset, did):
    h, calls = harness(superset)
    h.write_bytes(S + 4, struct.pack("<I", did))
    h.write_bytes(S + 0x1F0, struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF))
    r = h.call_function(h.va_of_file(PT_ENTRY), rcx=S, stop_at=(h.va_of_file(PT_AFTER_END),))
    assert r["reason"] == "stopped_at" and calls == []
    table = struct.unpack("<Q", h.uc.mem_read(S + 0x1000 + 0x15C8, 8))[0]
    assert table != 0


def test_the_vddci_compares_do_not_reach_the_printer(superset):
    h, calls = harness(superset)
    h.stub_function(0xD52B0, lambda uc: 0)
    h.stub_function(0x1084D4, lambda uc: S + 0x3000)
    h.stub_function(0xE7A10, lambda uc: 1)
    h.write_bytes(S + 0x70, struct.pack("<Q", S + 0x4000))
    h.write_bytes(S + 0x4000, struct.pack("<III", 1, 0x1234, 0x567))
    r = h.call_function(h.va_of_file(TH_ENTRY), rcx=S, rdx=0, r8=S + 0x5000,
                        stop_at=(h.va_of_file(TH_STOP),))
    assert r["reason"] == "stopped_at" and calls == []


@pytest.mark.parametrize("rung", ["smc-routing", "hawaii-mc", "evv-reader", "hawaii-powertune", "hawaii-superset",
                                  "hawaii-link", "hawaii-tiling", "hawaii-lanes", "hawaii-fan"])
def test_every_rung_has_a_boot_of_its_own_bytes(rung):
    """A rung stands on a boot whose candidate is the manifest's output, and which reached a session and shut down."""
    want = json.load(open(os.path.join(GRAFT, "manifest-%s.expect.json" % rung)))["output_sha256"]
    runs = glob.glob(os.path.join(RIG, "work", "runs", "attr-r*-%s-2026*" % rung, "run.json"))
    if not runs:
        pytest.skip("no run records on this machine")
    records = [json.load(open(r)) for r in runs]
    assert [r for r in records if r.get("candidate_sha256") == want and r.get("session_ready") is True
            and r.get("outcome") == "measured-shutdown"]
