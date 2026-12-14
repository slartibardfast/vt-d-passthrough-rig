"""The UploadMCFirmware guard under emulation (plan/0012#the-emulation-harness).

The check the task names: the harness drives the real guard bytes from the
ingested stageE image and reproduces the record - the reject on family 0x78
(assert path, return 2) and the accept with the dispatch byte's widened
bound (the pre-check call reached with edx = 0xa32). Skipped, never faked,
when the image is not ingested: a missing evidence file fails closed.

Bytes and addresses from work/dispatch-routing.md (live Ghidra addresses,
packed file offsets, the measured guard bytes).
"""
import hashlib
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import emulate

STAGE_E = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "rea", "stageE-ati2mtag.sys"))
STAGE_E_SHA256 = "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5"

GUARD_ENTRY_FILE = 0xFEEB4          # push rbx; sub rsp, 0x40
GUARD_BYTES_FILE = 0xFEEBA          # cmp dword [rcx+8], 0x14 ...
DISPATCH_BYTE_FILE = 0xFEEC6        # the 0x28 upper bound
PRECHECK_CALL_FILE = 0xFEECE        # call rel32 -> live 0xe8d58 (the 0xa32 pre-check)
PRECHECK_TARGET_FILE = 0xE7958      # live 0xe8d58 - 0x11400 + ... resolved via va_of_file
LIVE_TO_FILE_DELTA = 0x11400        # work/rea/FINDINGS.md: live VA - 0x11400 = packed file


@pytest.fixture(scope="module")
def image():
    if not os.path.exists(STAGE_E):
        pytest.skip("stageE image not ingested (work/rea); the harness never fakes it")
    data = open(STAGE_E, "rb").read()
    assert hashlib.sha256(data).hexdigest() == STAGE_E_SHA256
    return data




CANDIDATE = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "candidates", "smc-family.sys"))


@pytest.fixture(scope="function")
def candidate_image():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the smc-family candidate is not built; nothing is faked")
    return open(CANDIDATE, "rb").read()


@pytest.fixture(scope="function")
def harness(image):
    h = emulate.Harness(image)
    h.bind_imports()
    return h


def _hwmgr(h, family):
    """hwmgr+8 is chip_family (dispatch-routing.md)."""
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(64))
    h.write_bytes(addr + 8, family.to_bytes(4, "little"))
    return addr


def test_guard_bytes_match_the_record(harness):
    raw = harness.image[GUARD_BYTES_FILE:GUARD_BYTES_FILE + 20]
    assert raw == bytes.fromhex("83790814488bd97266837908287360ba320a0000")


def test_reject_on_family_0x78(harness):
    h = harness
    entry = h.va_of_file(GUARD_ENTRY_FILE)
    r = h.call_function(entry, rcx=_hwmgr(h, 0x78))
    assert r["reason"] == "returned", r
    assert r["regs"]["RAX"] == 2, hex(r["regs"]["RAX"])


def test_reject_on_family_below_the_low_bound(harness):
    h = harness
    entry = h.va_of_file(GUARD_ENTRY_FILE)
    r = h.call_function(entry, rcx=_hwmgr(h, 0x13))
    assert r["reason"] == "returned"
    assert r["regs"]["RAX"] == 2


def test_accept_reaches_the_precheck_call(harness):
    h = harness
    call_va = h.va_of_file(PRECHECK_CALL_FILE)
    r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, 0x20),
                        stop_at=(call_va,))
    assert r["reason"] == "stopped_at"
    assert r["regs"]["RDX"] == 0xA32


def test_family_0x78_accepted_once_the_bound_is_widened(harness):
    h = harness
    h.write_bytes(h.va_of_file(DISPATCH_BYTE_FILE), b"\x79")
    call_va = h.va_of_file(PRECHECK_CALL_FILE)
    r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, 0x78),
                        stop_at=(call_va,))
    assert r["reason"] == "stopped_at"
    assert r["regs"]["RDX"] == 0xA32
    assert r["regs"]["RCX"] == emulate.SCRATCH_BASE


GUARD2 = 0x10B105          # TF_PhwCIslands_UploadFirmware's guard (function 0x10B0A0)
GUARD2_CALL = 0x10B122     # the upload call on the accept path (file 0xfa722)
IMAGE_TABLE = 0x34BF10     # the table the accept path hands the uploader


def test_the_family_delta_admits_hawaii_at_our_own_guard(candidate_image):
    """The XP-idiomatic SMC family delta (fixtures/graft/manifest-smc-family.json)
    widens OUR upload guard's upper bound to admit our own family tag 0x78.
    Emulated on the patched candidate: family 0x78 passes the second guard and
    reaches the upload call with the image table pointer, where the base's
    function asserts instead."""
    h = emulate.Harness(candidate_image)
    h.bind_imports()
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(0x420))
    h.write_bytes(addr + 8, (0x78).to_bytes(4, "little"))       # our family tag
    h.write_bytes(addr + 0x3FC, (0xA5A5).to_bytes(4, "little")) # the upload argument
    import unicorn.x86_const as xc
    h.uc.reg_write(xc.UC_X86_REG_RBX, addr)                     # enter at the guard
    h.uc.reg_write(xc.UC_X86_REG_RDI, addr)
    r = h.call_function(GUARD2, stop_at=(GUARD2_CALL,))
    assert r["reason"] == "stopped_at", r
    assert r["regs"]["RDX"] == IMAGE_TABLE
    assert r["regs"]["R8"] == 0xA5A5


SMC_LOAD = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "candidates", "smc-load.sys"))


def test_combined_candidate_family_and_image():
    """The combined SMC-load candidate (manifest-smc-load.json): the guard
    admits our family tag, the descriptor's source buffer carries
    hawaii_smc.bin's 0x1FDEC-byte payload, and the emulated guard reaches the
    upload call. The copy itself (CIslands_UploadSMCFirmware 0x12BB30 through
    the 0x81 port behind the 0x90 latch) needs the accessor plumbing in the
    harness, recorded as the next step."""
    if not os.path.exists(SMC_LOAD):
        pytest.skip("the smc-load candidate is not built; nothing is faked")
    import hashlib
    img = open(SMC_LOAD, "rb").read()
    hsb = open(os.path.abspath(os.path.join(os.path.dirname(__file__), "..",
              "work", "linux-reference", "hawaii_smc.bin")), "rb").read()
    assert img[0xfa70e] == 0x79 and img[0xfeec6] == 0x79
    uc = hsb[0x100:0x100 + 0x1FDEC]
    assert img[0x319F20:0x319F20 + 0x1FDEC] == uc
    assert hashlib.sha256(img).hexdigest() == \
        "dc8d2651475a6b3c9c0c0b5845725df1facf9d51c727bfbd42091a70e0179d09"
    h = emulate.Harness(img)
    h.bind_imports()
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(0x420))
    h.write_bytes(addr + 8, (0x78).to_bytes(4, "little"))
    h.write_bytes(addr + 0x3FC, (0xA5A5).to_bytes(4, "little"))
    import unicorn.x86_const as xc
    h.uc.reg_write(xc.UC_X86_REG_RBX, addr)
    h.uc.reg_write(xc.UC_X86_REG_RDI, addr)
    r = h.call_function(GUARD2, stop_at=(GUARD2_CALL,))
    assert r["reason"] == "stopped_at"
    assert r["regs"]["RDX"] == IMAGE_TABLE
    assert r["regs"]["R8"] == 0xA5A5
