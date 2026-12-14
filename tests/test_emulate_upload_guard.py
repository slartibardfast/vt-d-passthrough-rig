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
