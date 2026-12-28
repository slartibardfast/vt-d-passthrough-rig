"""The leakage fill stub, executed before it is grafted (plan/0012#the-leakage-id-delta).

The stub runs at the second allocation call in `FUN_000ff598`, after the memset, with RBX holding the
hwmgr and RDX the allocation size. It must write the eight keys and values, leave RDX alone, and jump
to the allocation it stands in front of.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import leakage_stub

uc = pytest.importorskip("unicorn")

BASE = 0x200000
SENTINEL = BASE + 0x300
HWMGR = BASE + 0x400
PRIV = BASE + 0x1000


def run_stub(values=leakage_stub.HAWAII_LEAKAGE):
    blob = leakage_stub.build(BASE, resume=SENTINEL, values=values)
    u = uc.Uc(uc.UC_ARCH_X86, uc.UC_MODE_64)
    u.mem_map(BASE, 0x3000)
    u.mem_write(BASE, blob)
    u.mem_write(HWMGR, b"\x00" * 0x48 + struct.pack("<Q", PRIV))
    u.reg_write(uc.x86_const.UC_X86_REG_RBX, HWMGR)
    u.reg_write(uc.x86_const.UC_X86_REG_RDX, 0x28)
    u.reg_write(uc.x86_const.UC_X86_REG_RSP, BASE + 0x800)
    try:
        u.emu_start(BASE, SENTINEL)
    except uc.UcError:
        pass
    return u


def test_the_table_is_filled_with_eight_keyed_values():
    u = run_stub()
    count = struct.unpack("<H", u.mem_read(PRIV + 0x378, 2))[0]
    keys = struct.unpack("<8H", u.mem_read(PRIV + 0x37A, 16))
    vals = struct.unpack("<8H", u.mem_read(PRIV + 0x38A, 16))
    assert count == 8
    assert keys == tuple(range(0xFF01, 0xFF09))
    assert vals == leakage_stub.HAWAII_LEAKAGE


def test_the_allocation_size_survives_the_stub():
    u = run_stub()
    assert u.reg_read(uc.x86_const.UC_X86_REG_RDX) == 0x28


def test_every_value_is_inside_the_assert_bound():
    for v in leakage_stub.HAWAII_LEAKAGE:
        assert v <= leakage_stub.BOUND


@pytest.mark.skipif(
    not os.path.exists(os.path.join(os.path.dirname(__file__), "..", "290x-vbios.rom")),
    reason="the real VBIOS 290x-vbios.rom (sha256 %s) is absent; the run is not faked"
           % "e185ed8722af6d47920ce35dab47d7ecf661141a2e6ec02ea9908bf8ea586440")
def test_the_values_are_the_roms_cac_first_column():
    rom = open(os.path.join(os.path.dirname(__file__), "..", "290x-vbios.rom"), "rb").read()
    t = 0xA6B4
    assert rom[t] == 8
    col = tuple(struct.unpack_from("<H", rom, t + 1 + 6 * i)[0] for i in range(8))
    assert col == leakage_stub.HAWAII_LEAKAGE
