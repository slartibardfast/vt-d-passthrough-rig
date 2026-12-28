"""The clock/power-state tables, verified against the amdgpu reference (plan/0012#the-clock-and-power-state-table-delta).

The plan's delta asked to rebuild the peer's Tests C-G. What can be verified offline is the input
the driver's DPM machinery consumes: the PowerPlay state and clock arrays, parsed exactly as amdgpu's
`ci_parse_pplib_clock_info` reads them (`usEngineClockLow | ucEngineClockHigh << 16` and the same for
memory), must yield the card's known levels. The DPM table itself lives in SMC SRAM and is addressed
through the firmware header (`DpmTable` = 0x3F000), which the driver already reads.
"""
import os
import struct

import pytest

# The ROM is a real input, never committed (ground rule): the tests bind the card's
# own bytes, and a fixture would fake them. The skip names the hash so a successor
# knows which bytes the run owed.
ROM_SHA256 = "e185ed8722af6d47920ce35dab47d7ecf661141a2e6ec02ea9908bf8ea586440"
pytestmark = pytest.mark.skipif(
    not os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "290x-vbios.rom")),
    reason="the real VBIOS 290x-vbios.rom (sha256 %s) is absent; the run is not faked" % ROM_SHA256)

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ROM = os.path.join(RIG, "290x-vbios.rom")
PP = 0xA582


def arrays():
    rom = open(ROM, "rb").read()
    so = struct.unpack_from("<H", rom, PP + 9)[0]
    co = struct.unpack_from("<H", rom, PP + 0xB)[0]
    return rom, PP + so, PP + co


def clock_entries():
    rom, _sa, ca = arrays()
    n, size = rom[ca], rom[ca + 1]
    out = []
    for i in range(n):
        e = ca + 2 + i * size
        sclk = struct.unpack_from("<H", rom, e)[0] | (rom[e + 2] << 16)
        mclk = struct.unpack_from("<H", rom, e + 3)[0] | (rom[e + 5] << 16)
        out.append((sclk, mclk))
    return out


def states():
    rom, sa, _ca = arrays()
    n = rom[sa]
    p = sa + 1
    out = []
    for _ in range(n):
        levels = rom[p]
        nonclock = rom[p + 1]
        idx = list(rom[p + 2:p + 2 + levels])
        out.append((levels, nonclock, idx))
        p += 2 + levels
    return out


def test_three_clock_levels_are_the_cards_known_clocks():
    assert clock_entries() == [(104000, 130000), (72700, 125000), (30000, 15000)]


def test_two_states_and_their_levels():
    assert states() == [(1, 0, [0]), (2, 1, [2, 0])]


def test_the_boot_state_is_the_low_clock():
    """State 1 lists clock 2 first, which is the 300/150 MHz boot entry - the low state amdgpu takes
    as the boot performance level."""
    entries = clock_entries()
    levels, _nonclock, idx = states()[1]
    assert entries[idx[0]] == (30000, 15000)
    assert entries[idx[1]] == (104000, 130000)


@pytest.mark.skipif(
    not os.path.exists(os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")),
    reason="the real ucode work/linux-reference/hawaii_smc.bin (sha256 %s) is absent; "
           "real firmware is not committed"
           % "a281f69e608fe0492458164380729655d86abd34280fe9d1cd35f07f7fb57236")
def test_the_ucode_declares_the_dpm_table_the_driver_programs():
    """The clock table is the input; the DpmTable is where the driver puts it, and the firmware header
    names that address (0x3F000)."""
    b = open(os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin"), "rb").read()
    hdr = 0x100
    dpm = int.from_bytes(b[hdr + 0x34:hdr + 0x38], "big")   # the header is big-endian
    assert dpm == 0x3F000
