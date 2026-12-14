"""The SMC copy in emulation: CIslands_UploadSMCFirmware against the SMC bus.

The driver's uploader reaches the card through PHM_ReadRegister/PHM_WriteRegister and the OS-level
accessors; those two accessors are stubbed with the harness's SMC bus (an index/data pair over a
register file), so the driver's own copy loop runs unmodified and every dword it writes through the
0x81 port is recorded. The recorded image must equal hawaii_smc.bin's payload - the Q1 witness
chain completed with no card.
"""
import os
import struct

import pytest

import emulate

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")
HSB = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")

READ_ACCESSOR = 0x0E8358     # PHM_ReadRegister(hwmgr, address) -> value
WRITE_ACCESSOR = 0x0E83B0    # PHM_WriteRegister(hwmgr, address, value)
UPLOADER = 0x12BB30          # CIslands_UploadSMCFirmware
DESCRIPTOR = 0x34BF10        # count, 0, 0, size, source - as laid out in the image


def test_upload_smc_firmware_copies_the_ucode_onto_the_bus():
    if not (os.path.exists(CANDIDATE) and os.path.exists(HSB)):
        pytest.skip("candidate or ucode not present; the copy is not faked")
    img = open(CANDIDATE, "rb").read()
    hsb = open(HSB, "rb").read()
    size, offset, load = struct.unpack_from("<III", hsb, 20)
    assert size == 0x1FDEC
    uc = hsb[offset:offset + size]

    bus = emulate.SMCBus()
    h = emulate.Harness(img, smc_bus=bus)

    written = []

    def read_reg(uc_regs):
        import unicorn.x86_const as xc
        addr = uc_regs.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF
        return bus.regfile.get(addr, 0)

    def write_reg(uc_regs):
        import unicorn.x86_const as xc
        addr = uc_regs.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF
        value = uc_regs.reg_read(xc.UC_X86_REG_R8) & 0xFFFFFFFF
        bus.regfile[addr] = value
        written.append((addr, value))
        return 0

    h.stub_function(READ_ACCESSOR, read_reg)
    h.stub_function(WRITE_ACCESSOR, write_reg)

    # hwmgr scratch first (its zeroing must not cover the descriptor), then the
    # descriptor pointing at the candidate's filled source region
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(0x1000))
    desc = emulate.SCRATCH_BASE + 0x4000
    src_va = h.va_of_file(0x319F20)   # the descriptive pointer VA 0x32C120 through the file mapping
    h.write_bytes(desc, struct.pack("<IIIII", 1, 0, 0, size, src_va))
    import unicorn.x86_const as xc
    r = None
    # the accessors read registers via [hwmgr+0x40]; give them a page there
    h.write_bytes(addr + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x2000))
    r = h.call_function(UPLOADER, rcx=addr, rdx=desc, r8=0x40000, instruction_cap=2000000)
    assert r["reason"] == "returned", r
    stream = [v for (a, v) in written if a == 0x81]
    assert stream, "the upload loop wrote nothing through the 0x81 port"
    blob = b"".join(struct.pack(">I", v) for v in stream)
    assert blob == uc[:len(blob)], (len(blob), len(uc))
    assert len(blob) == size
