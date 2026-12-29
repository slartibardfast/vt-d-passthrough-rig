"""The Q1 evidence builder's own parsing; the dump half is proved on a recorded boot."""
import struct

import q1_evidence as q


def test_the_module_base_is_read_from_the_collector_s_list():
    text = "fffff80001000000 ntoskrnl.exe\nfffffadfaaec7000 ati2mtag.sys\n"
    assert q.module_base(text) == 0xFFFFFADFAAEC7000
    assert q.module_base("fffff80001000000 ntoskrnl.exe\n") is None


def test_the_descriptor_names_its_slot_relative_to_the_module():
    base = 0xFFFFFADFAAEC7000
    raw = struct.pack("<I4xIIQ", 1, 0x20000, 0x1FDEC, base + q.SOURCE_RVA)
    d = q.parse_descriptor(raw, base)
    assert (d["count"], d["load"], d["size"], d["source_rva"]) == (1, 0x20000, 0x1FDEC, q.SOURCE_RVA)


def test_the_flags_are_the_word_at_0x3f800():
    sram = bytearray(0x20000)
    struct.pack_into("<I", sram, 0x1F800, 1)
    assert q.flags_of(bytes(sram)) == 1
    assert q.flags_of(bytes(0x100)) is None


def test_the_state_comes_from_the_probe():
    state = {"smc": {"smc_firmware": True, "smc_clock_on": True, "smc_pc_c": "0x2055c",
                     "smc_pc_moving": True}}
    w = q.witness_of(state, bytes(0x20000))
    assert w["fw"] is True and w["pc_moving"] is True and w["flags"] == 0
