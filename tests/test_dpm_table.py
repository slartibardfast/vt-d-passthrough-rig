"""The DPM table the driver uploads (plan/0012#the-power-management-boots)."""
import os
import struct
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RIG))
import dpm_table as dt


def image(sclk=dt.SCLK, mclk=dt.MCLK, mv=1000):
    """A synthetic SRAM image, in smc-after.bin's word order."""
    w = [0] * (0x20000 // 4)
    t = 0x3F000

    def put(addr, value):
        w[(addr - dt.BASE) // 4] = value
    put(dt.TABLE_PTR, t)
    put(t + dt.COUNTS, struct.unpack(">I", bytes([len(sclk), len(mclk), 6, 8]))[0])
    for i, c in enumerate(sclk):
        put(t + dt.GRAPHICS + i * dt.GRAPHICS_SIZE + 0xC, c)
        put(t + dt.GRAPHICS + i * dt.GRAPHICS_SIZE + 4, mv * 4)
    for i, c in enumerate(mclk):
        put(t + dt.MEMORY + i * dt.MEMORY_SIZE + 0x10, c)
        put(t + dt.MEMORY + i * dt.MEMORY_SIZE, mv * 4)
    return struct.pack("<%dI" % len(w), *w)


def test_the_roms_levels_with_voltages_pass():
    ok, _ = dt.judge(dt.decode(image()))
    assert ok


@pytest.mark.parametrize("bad", [dict(mclk=[130000]), dict(sclk=dt.SCLK[:-1]), dict(mv=0),
                                 dict(mv=0xFF02 // 4)])
def test_a_missing_level_or_an_unread_voltage_fails(bad):
    ok, why = dt.judge(dt.decode(image(**bad)))
    assert not ok and why


@pytest.mark.parametrize("fill", [0, 0xFF])
def test_an_sram_without_a_table_is_not_a_pass(fill, tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(bytes([fill]) * 0x20000)
    assert dt.main(["", str(p)]) == 1


def runs(arm):
    return sorted((RIG / "work" / "runs").glob("attr-r*-%s-2026*/smc-after.bin" % arm))


@pytest.mark.parametrize("arm", ["evv-reader", "hawaii-powertune", "hawaii-superset", "hawaii-link"])
def test_the_recorded_boots_carry_the_roms_levels(arm):
    found = runs(arm)
    if not found:
        pytest.skip("no %s boot is recorded on this machine" % arm)
    for path in found:
        ok, why = dt.judge(dt.decode(path.read_bytes()))
        assert ok, (path, why)
