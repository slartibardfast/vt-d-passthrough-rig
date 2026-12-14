"""The patched powertune select, run end to end in the harness.

`plan/0012#the-ci-device-id-delta` asks for the gate "with no assert path taken". The stub's own
emulation (`test_powertune_stub.py`) proves the case; this runs the *function*, on the candidate
image, from its entry: our DID `0x67B0` must reach the label after the select with the Hawaii table
stored, and the assert printer must never be called. A control DID must take the original path with
the displaced subtraction performed.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import emulate

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "ci-did-switch.sys")

SELECT_FILE = 0x119D3C          # VA 0x12A73C
AFTER_FILE = SELECT_FILE + (0x12A7E3 - 0x12A73C)
RESUME_FILE = SELECT_FILE + (0x12A754 - 0x12A73C)
ASSERT_FN = 0x0DA64C
CTX_STORE = 0x15C8
CI_BASE = 0x6640


def harness():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the delta candidate is not built on this machine")
    h = emulate.Harness(open(CANDIDATE, "rb").read())
    h.bind_imports()
    return h


def fake_hwmgr(h, did):
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(0x1000))
    h.write_bytes(addr + 4, did.to_bytes(4, "little"))
    h.write_bytes(addr + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x800))
    h.write_bytes(addr + 0x48, struct.pack("<Q", emulate.SCRATCH_BASE + 0x1000))
    return addr


def test_our_did_stores_the_hawaii_table_and_takes_no_assert_path():
    h = harness()
    assert_calls = []
    h.stub_function(ASSERT_FN, lambda regs: assert_calls.append(1) or 0)
    hwmgr = fake_hwmgr(h, 0x67B0)
    r = h.call_function(h.va_of_file(SELECT_FILE), rcx=hwmgr,
                        stop_at=(h.va_of_file(AFTER_FILE),))
    assert r["reason"] == "stopped_at", r
    stored = struct.unpack("<Q", h.uc.mem_read(emulate.SCRATCH_BASE + 0x1000 + CTX_STORE, 8))[0]
    assert stored, "no table was stored"
    body = bytes(h.uc.mem_read(stored, 0x10))
    assert body[:6] == bytes((1, 0x0F, 0xFD, 0x19, 5, 0x14)), body.hex(" ")
    assert int.from_bytes(body[12:16], "little") == 0xB0000, "the XT gradient must be stored"
    assert assert_calls == [], "the assert path was taken for a Hawaii DID"


def test_another_ci_did_takes_the_original_chain_head():
    h = harness()
    hwmgr = fake_hwmgr(h, 0x6650)
    r = h.call_function(h.va_of_file(SELECT_FILE), rcx=hwmgr,
                        stop_at=(h.va_of_file(RESUME_FILE),))
    assert r["reason"] == "stopped_at", r
    assert r["regs"]["RAX"] == 0x6650 - CI_BASE, hex(r["regs"]["RAX"])
    stored = struct.unpack("<Q", h.uc.mem_read(emulate.SCRATCH_BASE + 0x1000 + CTX_STORE, 8))[0]
    assert stored == 0, "a non-Hawaii DID must not be given a table by the stub"
