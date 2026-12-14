"""The VBIOS table anchors match the card's own measured record (plan/0004 A.6).

Two tables are identified by size and revision against hwprobe's measurement of
this exact 290X; the test pins them so a later decode cannot silently drift.
The remaining decode (the PPLIB internal layout, the voltage-object table) is
open in work/rea/vbios-tables-notes.md rather than guessed.
"""
import os

import pytest

ROM = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "290x-vbios.rom"))


@pytest.fixture(scope="module")
def rom():
    if not os.path.exists(ROM):
        pytest.skip("the card's VBIOS is not present; anchors are not faked")
    return open(ROM, "rb").read()


def test_rom_header(rom):
    assert len(rom) == 131072
    assert rom[0:2] == b"\x55\xaa"
    assert rom[0x218:0x21C] == b"ATOM"


def test_powerplay_table_anchor(rom):
    off = 0xA582
    size, fmt, content = int.from_bytes(rom[off:off + 2], "little"), rom[off + 2], rom[off + 3]
    assert size == 648          # A.6: PowerPlayInfo 648 bytes
    assert fmt == 6 and content == 1


def test_asic_profiling_info_anchor(rom):
    off = 0xB2C4
    size, fmt, content = int.from_bytes(rom[off:off + 2], "little"), rom[off + 2], rom[off + 3]
    assert size == 148          # A.6: 148 bytes
    assert fmt == 3 and content == 1    # A.6: revision 3.1
