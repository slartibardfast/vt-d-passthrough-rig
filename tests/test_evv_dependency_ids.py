"""The EVV premise, resolved from the ROM's dependency tables (plan/0012#the-evv-delta).

The VDDC dependency tables carry their voltages as **EVV ids**: the lowest state is a literal 968 mV
and every other state is `0xFF02..0xFF08`. Win7 resolves those ids at runtime by ATOM command 0x50;
our driver resolves them through the id-keyed table that `PhwCIslands_PatchWithVddcLeakage` reads.

So the three facts that must agree are:
  - the dependency tables use ids `0xFF02..0xFF08` and the literal 968;
  - the CAC leakage table's first column is that same ladder (968, 1062, ... 1287);
  - the fill stub's keys are `0xFF01..0xFF08`.

The first two are the ROM's own bytes; the third is our table. This test binds them.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import leakage_stub

ROM_SHA256 = "e185ed8722af6d47920ce35dab47d7ecf661141a2e6ec02ea9908bf8ea586440"
pytestmark = pytest.mark.skipif(
    not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "290x-vbios.rom")),
    reason="the real VBIOS 290x-vbios.rom (sha256 %s) is absent; the run is not faked" % ROM_SHA256)

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ROM = os.path.join(RIG, "290x-vbios.rom")
PP_TABLE = 0xA582
SCLK_DEP = 54          # offsetof(POWERPLAYTABLE5, usVddcDependencyOnSCLKOffset)
VDDC_MCLK_DEP = 58


def dependency(off):
    rom = open(ROM, "rb").read()
    t = PP_TABLE
    o = struct.unpack_from("<H", rom, t + off)[0]
    p = t + o
    n = rom[p]
    out = []
    for i in range(n):
        e = p + 1 + 5 * i
        low = struct.unpack_from("<H", rom, e)[0]
        high = rom[e + 2]
        volt = struct.unpack_from("<H", rom, e + 3)[0]
        out.append((low, high, volt))
    return out


def test_the_dependency_tables_carry_the_evv_ids():
    for off in (SCLK_DEP, VDDC_MCLK_DEP):
        rows = dependency(off)
        volts = [v for _low, _high, v in rows]
        assert volts[0] == 968, volts
        assert volts[1:] == list(range(0xFF02, 0xFF02 + len(volts) - 1)), volts


def test_the_cac_first_column_is_the_ladder_those_ids_name():
    rom = open(ROM, "rb").read()
    t = 0xA6B4
    assert rom[t] == 8
    col = tuple(struct.unpack_from("<H", rom, t + 1 + 6 * i)[0] for i in range(8))
    assert col == leakage_stub.HAWAII_LEAKAGE


def test_the_fill_stubs_keys_are_the_id_space_the_dependency_tables_use():
    keys = tuple(0xFF01 + i for i in range(len(leakage_stub.HAWAII_LEAKAGE)))
    assert keys[0] == 0xFF01 and keys[-1] == 0xFF08
    # every dependency id above the literal base is in the table
    for _low, _high, volt in dependency(SCLK_DEP):
        if volt >= 0xFF01:
            assert volt in keys, hex(volt)
