"""The leakage table's contract (plan/0012#the-leakage-id-delta).

`PhwCIslands_PatchWithVddcLeakage` (VA 0x110294) maps a vddc index through a table held in the
hwmgr private struct:

    count  = u16 at [priv + 0x378]
    keys   = u16 at [priv + 0x37a + i*2]      (the EVV ids, 0xff..0x106)
    values = u16 at [priv + 0x38a + i*2]      (the leakage the table supplies)
    assert if the resulting value is above 0xff00 (cislands_hwmgr.c[6696])

The struct is allocated and zeroed at init (FUN_000ff598: 0x2e8 bytes, then memset), and **nothing
anywhere writes the count**, so the lookup never runs and 42 asserts fire per boot. That is why this
delta is a code insertion - a fill of the heap table at init - and not a data patch like the SMC
image was. The test pins the binary's own instructions, so the offsets cannot drift silently.
"""
import os

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")
VBios = os.path.join(RIG, "290x-vbios.rom")

FUNC_VA = 0x110294
FUNC_FILE = FUNC_VA - 0x10A00

COUNT = bytes.fromhex("450fb79178030000")       # movzx r10d, word [r9+0x378]
KEYS = bytes.fromhex("4d8d817a030000")          # lea r8, [r9+0x37a]
VALUES = bytes.fromhex("410fb78c498a030000")    # movzx ecx, word [r9+rcx*2+0x38a]
BOUND = bytes.fromhex("813a01ff0000")           # cmp dword [rdx], 0xff01


def blob():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the candidate is not built on this machine")
    return open(CANDIDATE, "rb").read()


def test_the_patch_reads_its_table_at_the_pinned_offsets():
    body = blob()[FUNC_FILE:FUNC_FILE + 0x84]
    for pattern, name in ((COUNT, "count +0x378"), (KEYS, "keys +0x37a"),
                          (VALUES, "values +0x38a"), (BOUND, "0xff01 bound")):
        assert pattern in body, name


@pytest.mark.skipif(
    not os.path.exists(VBios),
    reason="the real VBIOS 290x-vbios.rom (sha256 %s) is absent; the run is not faked"
           % "e185ed8722af6d47920ce35dab47d7ecf661141a2e6ec02ea9908bf8ea586440")
def test_the_powerplay_table_is_a_v5_and_names_a_cac_leakage_table():
    """0x58 bytes is POWERPLAYTABLE5, whose +0x4E is usCACLeakageTableOffset, not a PowerTune
    pointer. The earlier note called that read a dead end; it was the wrong struct, not a wrong
    table."""
    rom = open(VBios, "rb").read()
    t = 0xA582
    size = int.from_bytes(rom[t + 0x13:t + 0x15], "little")
    assert size == 0x58, hex(size)
    off = int.from_bytes(rom[t + 0x4E:t + 0x50], "little")
    assert off == 0x132
    assert rom[t + off] == 8, "the CAC leakage table's revision byte"
