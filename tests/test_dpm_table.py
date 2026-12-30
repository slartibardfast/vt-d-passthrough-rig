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
    for i, word in enumerate((0x00010100, 0x00010100, 0x00060100, 0x00060100, 0x02060100, 0x02060100)):
        put(t + dt.LINK + i * dt.LINK_SIZE, word)
    return struct.pack("<%dI" % len(w), *w)


def test_the_link_levels_are_read_as_speed_and_width(tmp_path, capsys):
    """What the final build uploads: 2.5 GT/s x1 at idle up to 8 GT/s x16."""
    d = dt.decode(image())
    assert d["links"][0] == {"gts": 2.5, "lanes": 1} and d["links"][5] == {"gts": 8.0, "lanes": 16}
    p = tmp_path / "x.bin"
    p.write_bytes(image())
    assert dt.main(["", str(p)]) == 0
    assert "link     5  8.0 GT/s x16" in capsys.readouterr().out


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


@pytest.mark.parametrize("arm", ["evv-reader", "hawaii-powertune", "hawaii-superset", "hawaii-link", "hawaii-tiling"])
def test_the_recorded_boots_carry_the_roms_levels(arm):
    found = runs(arm)
    if not found:
        pytest.skip("no %s boot is recorded on this machine" % arm)
    for path in found:
        ok, why = dt.judge(dt.decode(path.read_bytes()))
        assert ok, (path, why)
