"""The emulation harness's own laws (plan/0012#the-emulation-harness).

Synthetic fixtures only: a minimal PE32+ whose .text is two instructions
(mov eax, imm32; ret), the SMC bus law, and the VBIOS header law. The real
image's guard test lives in test_emulate_upload_guard.py and runs against
the ingested stageE image.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import emulate


def synthetic_pe32plus_with_code(code, file_align=0x200, sect_align=0x1000):
    dos = bytearray(0x80)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x80)
    pe = bytearray(24 + 240)
    pe[0:4] = b"PE\0\0"
    struct.pack_into("<H", pe, 6, 1)                      # one section
    struct.pack_into("<H", pe, 4 + 16, 240)
    opt = 24
    struct.pack_into("<H", pe, opt, 0x20B)
    struct.pack_into("<Q", pe, opt + 24, 0x140000000)     # ImageBase
    struct.pack_into("<I", pe, opt + 32, sect_align)
    struct.pack_into("<I", pe, opt + 36, file_align)
    struct.pack_into("<I", pe, opt + 60, file_align)
    struct.pack_into("<I", pe, opt + 56, sect_align * 2)
    headers = bytearray(file_align)
    headers[0:len(dos)] = dos
    headers[0x80:0x80 + len(pe)] = pe
    h = bytearray(40)
    h[0:6] = b".text\0"
    struct.pack_into("<IIIIII", h, 8, file_align, sect_align, file_align, file_align, 0, 0)
    struct.pack_into("<I", h, 32, 0x60000020)
    headers[0x80 + 24 + 240:0x80 + 24 + 240 + 40] = h
    return bytes(headers) + code.ljust(file_align, b"\x90")


def test_smc_bus_records_pair_writes_with_their_smc_address():
    bus = emulate.SMCBus()
    bus.write(0x200, 0x3F800, 4)          # pair 0 index: FIRMWARE_FLAGS
    bus.write(0x204, 0x1, 4)              # pair 0 data: write 1 to 0x3F800
    bus.write(0x208, 0x80000370, 4)       # pair 1 index: SMC_PC_C
    assert bus.read(0x204, 4) == 0x1      # the register file holds the dword
    assert bus.writes == [(0, 0x3F800, 0x1)]
    assert bus.reads == [(0, 0x3F800)]
    assert bus.read(0x20C, 4) == 0        # pair 1 data: the PC dword, unset
    assert bus.reads[-1] == (1, 0x80000370)


def test_smc_bus_rejects_non_dword():
    with pytest.raises(emulate.EmulationError):
        emulate.SMCBus().write(0x200, 1, 2)


def test_synthetic_image_maps_and_runs_to_its_sentinel():
    code = bytes.fromhex("b839050000c3")  # mov eax, 0x539; ret
    h = emulate.Harness(synthetic_pe32plus_with_code(code))
    va = h.va_of_file(0x200)              # .text's raw offset in the synthetic image
    r = h.call_function(va)
    assert r["reason"] == "returned"
    assert r["regs"]["RAX"] == 0x539


def test_stop_at_observes_a_code_address_with_registers():
    code = bytes.fromhex("b83905000090c3")     # mov eax,0x539; nop; ret
    h = emulate.Harness(synthetic_pe32plus_with_code(code))
    va = h.va_of_file(0x200)
    r = h.call_function(va, stop_at=(va + 5,))
    assert r["reason"] == "stopped_at"
    assert r["regs"]["RAX"] == 0x539


def test_call_into_a_stub_slot_is_recorded_and_returns():
    # mov rax, imm64 (the stub slot); call rax; ret
    code = bytes.fromhex("48b8") + struct.pack("<Q", emulate.IMPORT_BASE + 0x20) \
        + bytes.fromhex("ffd0c3")
    h = emulate.Harness(synthetic_pe32plus_with_code(code))
    h.stub_import("ntoskrnl!MmGetSystemRoutineStub", emulate.IMPORT_BASE + 0x20)
    va = h.va_of_file(0x200)
    r = h.call_function(va)
    assert r["reason"] == "returned"
    assert len(r["calls"]) == 1
    assert r["calls"][0].addr == emulate.IMPORT_BASE + 0x20


def test_mmio_smc_pairs_drive_the_bus():
    bus = emulate.SMCBus()
    code = bytes.fromhex("b8") + struct.pack("<I", 0xFEE00200) \
        + bytes.fromhex("b9") + struct.pack("<I", 0x3F800) \
        + bytes.fromhex("8908c3")              # mov [rax], ecx; ret -> index write pair 0
    h = emulate.Harness(synthetic_pe32plus_with_code(code), smc_bus=bus)
    va = h.va_of_file(0x200)
    h.call_function(va)
    assert bus.index[0] == 0x3F800


def test_vbios_loader_law():
    assert emulate.load_vbios(b"\x55\xaa" + b"\0" * 0x400)
    with pytest.raises(emulate.EmulationError):
        emulate.load_vbios(b"\x12\x34" + b"\0" * 0x400)
    with pytest.raises(emulate.EmulationError):
        emulate.load_vbios(b"")
