"""The filled table, read by its consumer (plan/0012#the-leakage-id-delta).

`FUN_00110294` maps an EVV id through the private table and asserts when the result is above 0xff00.
The fill stub runs first (in the image, at the new section), then the consumer runs on the same
private struct: an id must come back as its CAC value, and the assert printer must not be called.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import emulate
import leakage_stub

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "leakage-id.sys")
CONSUMER_FILE = 0xFF894         # VA 0x110294, FUN_00110294
ALLOC_TARGET_FILE = 0xC4914     # VA 0xD5314, where the fill stub hands off
STUB_VA = 0x88C000              # the .lkstub section's preferred VA

HWMGR = emulate.SCRATCH_BASE
PRIV = emulate.SCRATCH_BASE + 0x1000


def harness():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the delta candidate is not built on this machine")
    h = emulate.Harness(open(CANDIDATE, "rb").read())
    h.bind_imports()
    assert_calls = []
    h.stub_function(0x0DA64C, lambda regs: assert_calls.append(1) or 0)
    h.write_bytes(HWMGR, bytes(0x1000))
    h.write_bytes(HWMGR + 0x48, struct.pack("<Q", PRIV))
    return h, assert_calls


def fill(h):
    import unicorn.x86_const as xc
    h.uc.reg_write(xc.UC_X86_REG_RBX, HWMGR)
    r = h.call_function(STUB_VA, rdx=0x28, stop_at=(h.va_of_file(ALLOC_TARGET_FILE),))
    assert r["reason"] == "stopped_at", r


def test_an_evv_id_comes_back_as_its_cac_value_with_no_assert():
    h, assert_calls = harness()
    fill(h)
    slot = emulate.SCRATCH_BASE + 0x2000
    h.write_bytes(slot, struct.pack("<I", 0xFF01))
    r = h.call_function(h.va_of_file(CONSUMER_FILE), rcx=HWMGR, rdx=slot)
    assert r["reason"] == "returned", r
    assert struct.unpack("<I", h.uc.mem_read(slot, 4))[0] == leakage_stub.HAWAII_LEAKAGE[0]
    assert assert_calls == [], "the assert path was taken with a filled table"


def test_without_the_fill_the_consumer_would_assert():
    """The control: the same call with an empty table takes the assert path, which is the defect."""
    h, assert_calls = harness()
    slot = emulate.SCRATCH_BASE + 0x2000
    h.write_bytes(slot, struct.pack("<I", 0x10000))     # a value no empty table can map
    r = h.call_function(h.va_of_file(CONSUMER_FILE), rcx=HWMGR, rdx=slot)
    assert r["reason"] == "returned", r
    assert assert_calls != [], "the unfilled table should have asserted"
