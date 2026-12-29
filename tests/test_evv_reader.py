"""The EVV read in the driver's own leakage reader (plan/0012#the-leakage-id-delta, call/0065).

FUN_00108bdc clears the vddc and vddci tables and refills them, on the constructor PHM_Initialize
picks for family 0x78. Its lookup expects a revision 2 profiling table; this card's ROM is
revision 3.1 and its ids 0xFF02..0xFF08 are EVV ids, answered by ATOM command 0x50. The delta
replaces the lookup inside that function and keeps its prologue, frame and single caller.
"""
import json
import os
import struct
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import emulate
import evv_reader
import graft

GRAFT = os.path.join(RIG, "fixtures", "graft")
MANIFEST = os.path.join(GRAFT, "manifest-evv-reader.json")
EXPECT = os.path.join(GRAFT, "manifest-evv-reader.expect.json")
BASE = os.path.join(RIG, "work", "candidates", "smc-routing.sys")

READER, CALLER, CONSUMER = 0x108BDC, 0x111649, 0x1103A4
ATOM_EXEC, ASSERT_FN = 0xD5AE0, 0xDA64C
# hwmgr+0x68 as the kd-cycle-03 hang dump holds it: (sclk in 10 kHz, vddc or EVV id)
SCLK_TABLE = [(30000, 0x3C8), (51600, 0xFF02), (75600, 0xFF03), (87300, 0xFF04),
              (92500, 0xFF05), (97300, 0xFF06), (101600, 0xFF07), (104000, 0xFF08)]
S = emulate.SCRATCH_BASE
HWMGR, PRIV, TABLE, CTX = S, S + 0x1000, S + 0x2000, S + 0x3000


@pytest.fixture(scope="module")
def base():
    if not os.path.exists(BASE):
        pytest.skip("smc-routing.sys is not built on this machine; nothing is faked")
    return open(BASE, "rb").read()


@pytest.fixture(scope="module")
def candidate(base):
    return graft.apply_manifest(base, json.load(open(MANIFEST)), {})


def setup(image, table=SCLK_TABLE):
    h = emulate.Harness(image)
    h.bind_imports()
    h.write_bytes(S, bytes(0x4000))
    h.write_bytes(HWMGR + 0x40, struct.pack("<QQ", CTX, PRIV))
    h.write_bytes(PRIV + 0x378, struct.pack("<H", 5))       # stale: the reader must clear it
    if table is not None:
        h.write_bytes(HWMGR + 0x68, struct.pack("<Q", TABLE))
        h.write_bytes(TABLE, struct.pack("<I", len(table))
                      + b"".join(struct.pack("<II", *e) for e in table))
    return h


def read(h, answer):
    """Run the reader; `answer(id, sclk)` is (result, mV) from ATOM command 0x50."""
    import unicorn.x86_const as xc
    asked = []

    def atom(uc_or_regs):
        reg = h.uc.reg_read
        ps = reg(xc.UC_X86_REG_R8)
        kind, mode, vid, sclk = struct.unpack("<BBHI", h.uc.mem_read(ps, 8))
        asked.append((reg(xc.UC_X86_REG_RCX), reg(xc.UC_X86_REG_RDX), kind, mode, vid, sclk))
        ok, mv = answer(vid, sclk)
        h.uc.mem_write(ps, struct.pack("<H", mv))
        return ok

    h.stub_function(ATOM_EXEC, atom)
    r = h.call_function(READER, rcx=HWMGR)
    assert r["reason"] == "returned" and r["regs"]["RAX"] == 1, r
    n = struct.unpack("<H", h.uc.mem_read(PRIV + 0x378, 2))[0]
    ids = struct.unpack("<%dH" % n, h.uc.mem_read(PRIV + 0x37A, 2 * n))
    mvs = struct.unpack("<%dH" % n, h.uc.mem_read(PRIV + 0x38A, 2 * n))
    return asked, dict(zip(ids, mvs))


def test_family_0x78_constructs_through_the_readers_caller(base):
    def at(va, n):
        return base[va - 0x10A00:va - 0x10A00 + n]
    assert at(0xD00E1, 3) == bytes.fromhex("833e69")        # family 0x69 ->
    assert 0xD0114 + 7 + struct.unpack("<i", at(0xD0117, 4))[0] == 0xFF598
    assert at(0xD00EB, 3) == bytes.fromhex("833e78")        # family 0x78 ->
    assert 0xD0102 + 7 + struct.unpack("<i", at(0xD0105, 4))[0] == 0x111334
    assert 0x111334 < CALLER < 0x111C00
    assert CALLER + 5 + struct.unpack("<i", at(CALLER + 1, 4))[0] == READER


def test_the_reader_asks_atom_for_each_id_at_its_own_clock(candidate):
    asked, table = read(setup(candidate), lambda vid, sclk: (1, 900 + (vid & 0xF)))
    want = [(vid, sclk) for sclk, vid in SCLK_TABLE if vid >= 0xFF01]
    assert asked == [(CTX, 0x50, 1, 9, vid, sclk) for vid, sclk in want]
    assert table == {vid: 900 + (vid & 0xF) for vid, _ in want}


@pytest.mark.parametrize("answer", [(0, 1000), (1, 0), (1, 2000), (1, 0xFF03)])
def test_an_unusable_answer_is_not_stored(candidate, answer):
    _asked, table = read(setup(candidate), lambda vid, sclk: answer)
    assert table == {}


def test_the_highest_valid_answer_is_stored(candidate):
    _asked, table = read(setup(candidate), lambda vid, sclk: (1, 1999))
    assert set(table.values()) == {1999}


def test_a_missing_or_empty_table_asks_nothing(candidate):
    for t in (None, []):
        assert read(setup(candidate, t), lambda vid, sclk: (1, 1000)) == ([], {})


def test_the_consumer_stops_asserting_once_the_reader_has_run(candidate):
    for fill, expected in ((False, 7), (True, 0)):
        h = setup(candidate)
        if fill:
            read(h, lambda vid, sclk: (1, 900 + (vid & 0xF)))
        else:
            h.write_bytes(PRIV + 0x378, bytes(2))
        asserts = []
        h.stub_function(ASSERT_FN, lambda regs: asserts.append(1) or 0)
        assert h.call_function(CONSUMER, rcx=HWMGR)["reason"] == "returned"
        assert len(asserts) == expected
        if fill:
            got = [struct.unpack("<I", h.uc.mem_read(TABLE + 8 + 8 * i, 4))[0] for i in range(8)]
            assert got == [0x3C8] + [900 + i for i in range(2, 9)]


def test_the_patch_stays_inside_the_function_after_its_prologue(base, candidate):
    lo, hi = 0x108C03 - 0x10A00, 0x108CBF - 0x10A00
    diff = [i for i, (a, b) in enumerate(zip(base, candidate)) if a != b]
    assert all(lo <= i < hi or 0x150 <= i < 0x154 for i in diff)
    assert len(evv_reader.build()) == hi - lo


def test_graft_check_accepts_it_as_deployable(base):
    r = subprocess.run([sys.executable, os.path.join(RIG, "graft-check.py"), "--base", BASE,
                        "--manifest", MANIFEST, "--expect", EXPECT, "--dry-run",
                        "--require-deployable"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_emulation_gate_passes_the_built_candidate():
    path = os.path.join(RIG, "work", "candidates", "evv-reader.sys")
    if not os.path.exists(path):
        pytest.skip("evv-reader.sys is not built on this machine")
    r = subprocess.run([sys.executable, os.path.join(RIG, "emulation-gate.py"), path],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
