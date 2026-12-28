"""The state and clock arrays this ROM carries (plan/0012#the-clock-and-power-state-table-delta).

The plan asks the x64 port to rebuild "Tests C to G - clock tables, pipeline unlock, power states",
the peer actions plan/0004 names without content. What *is* in this repository is the ROM the port
reads: two DPM states and three clock entries, whose 24-bit values are the card's known clocks. This
pins that much, so a re-scoped task ("our walker's levels match the amdgpu reference for this
table") has something checkable behind it.
"""
import os
import struct

import pytest

ROM_SHA256 = "e185ed8722af6d47920ce35dab47d7ecf661141a2e6ec02ea9908bf8ea586440"
pytestmark = pytest.mark.skipif(
    not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "290x-vbios.rom")),
    reason="the real VBIOS 290x-vbios.rom (sha256 %s) is absent; the run is not faked" % ROM_SHA256)

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ROM = os.path.join(RIG, "290x-vbios.rom")
PP = 0xA582
STATE_ARRAY = 0x58          # u16 at +9 for revision >= 6; the notes read 0x58 here
CLOCK_ARRAY = 0x60


def rom():
    return open(ROM, "rb").read()


def test_two_states_and_three_clock_entries():
    b = rom()
    assert b[PP + STATE_ARRAY] == 2, b[PP + STATE_ARRAY]
    assert b[PP + CLOCK_ARRAY] == 3, b[PP + CLOCK_ARRAY]


def test_the_three_clock_values_are_the_cards_known_clocks():
    b = rom()
    start = PP + CLOCK_ARRAY
    blob = b[start:start + 0x30]
    # 24-bit little-endian pairs, as the decode recorded them: engine 1040/1300 MHz (10 kHz units)
    # and the memory clock 1250 MHz.
    values = {0x019640, 0x01FBD0, 0x01E848}
    found = set()
    for i in range(len(blob) - 3):
        v = int.from_bytes(blob[i:i + 3], "little")
        if v in values:
            found.add(v)
    assert found == values, sorted(hex(v) for v in found)
