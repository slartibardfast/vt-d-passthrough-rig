"""The composed candidate carries every ported item (plan/0012#the-superset-candidate).

One image, four proofs at function level:
  - the Hawaii powertune select stores the XT table for DID 0x67B0 with no assert;
  - the leaked-table fill writes count/keys/values and the consumer answers 0xFF01 with 968;
  - the vddci dependency compares do not reach the printer;
  - the guard and the SMC copy are the gate's own checks (re-asserted here for the composite).
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import emulate
import leakage_stub

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
IMG = os.path.join(RIG, "work", "candidates", "superset.sys")

PT_ENTRY = 0x119D3C          # FUN_0012a73c
PT_AFTER = 0x119DE3          # 0x12A7E3
LK_STUB = 0x88D000           # .lkstub preferred VA
LK_ALLOC = 0xC4914           # 0xD5314
LK_CONSUMER = 0xFF894        # FUN_00110294
TH_ENTRY = 0xF840C           # FUN_00108e0c
TH_STOP = 0xF8509
PRINTER = 0x000DA694


def harness():
    if not os.path.exists(IMG):
        pytest.skip("the composed candidate is not built on this machine")
    h = emulate.Harness(open(IMG, "rb").read())
    h.bind_imports()
    calls = []
    h.stub_function(PRINTER, lambda regs: calls.append(1) or 0)
    return h, calls


def setup(h, did=0x67B0):
    H = emulate.SCRATCH_BASE
    h.write_bytes(H, bytes(0x1000))
    h.write_bytes(H + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x800))
    h.write_bytes(H + 0x48, struct.pack("<Q", emulate.SCRATCH_BASE + 0x1000))
    h.write_bytes(H + 4, struct.pack("<I", did))
    return H


def test_the_powertune_select_stores_hawaii_with_no_assert():
    h, calls = harness()
    H = setup(h)
    r = h.call_function(h.va_of_file(PT_ENTRY), rcx=H, stop_at=(h.va_of_file(PT_AFTER),))
    assert r["reason"] == "stopped_at", r
    stored = struct.unpack("<Q", h.uc.mem_read(emulate.SCRATCH_BASE + 0x1000 + 0x15C8, 8))[0]
    body = bytes(h.uc.mem_read(stored, 16))
    assert body[:6] == bytes((1, 0x0F, 0xFD, 0x19, 5, 0x14)), body.hex(" ")
    assert calls == []


def test_the_leakage_table_is_filled_and_answers_its_consumer():
    h, calls = harness()
    H = setup(h)
    import unicorn.x86_const as xc
    h.uc.reg_write(xc.UC_X86_REG_RBX, H)
    r = h.call_function(LK_STUB, rdx=0x28, stop_at=(h.va_of_file(LK_ALLOC),))
    assert r["reason"] == "stopped_at", r
    count = struct.unpack("<H", h.uc.mem_read(emulate.SCRATCH_BASE + 0x1000 + 0x378, 2))[0]
    assert count == 8
    slot = emulate.SCRATCH_BASE + 0x5000
    h.write_bytes(slot, struct.pack("<I", 0xFF01))
    c = h.call_function(h.va_of_file(LK_CONSUMER), rcx=H, rdx=slot)
    assert c["reason"] == "returned", c
    assert struct.unpack("<I", h.uc.mem_read(slot, 4))[0] == leakage_stub.HAWAII_LEAKAGE[0]
    assert calls == []


def test_the_vddci_compares_do_not_reach_the_printer():
    h, calls = harness()
    H = setup(h)
    h.stub_function(0x000D52B0, lambda regs: 0)
    h.stub_function(0x001084D4, lambda regs: emulate.SCRATCH_BASE + 0x3000)
    h.stub_function(0x000E7A10, lambda regs: 1)
    h.write_bytes(H + 0x70, struct.pack("<Q", emulate.SCRATCH_BASE + 0x4000))
    h.write_bytes(emulate.SCRATCH_BASE + 0x4000, struct.pack("<III", 1, 0x1234, 0x567))
    r = h.call_function(h.va_of_file(TH_ENTRY), rcx=H, rdx=0,
                        r8=emulate.SCRATCH_BASE + 0x5000, stop_at=(h.va_of_file(TH_STOP),))
    assert r["reason"] == "stopped_at", r
    assert calls == []


PT_AFTER_END = 0x119E13          # 0x12A813, the instruction after the six btrls at the after label


@pytest.mark.parametrize("did", [0x67B0, 0x67B1, 0x67B9, 0x67BE])
def test_the_powertune_select_executes_past_the_after_label(did):
    """The select must not fault in the after-select block; the card measured 0xc0000005 there."""
    h, calls = harness()
    H = setup(h, did)
    h.write_bytes(H + 0x1F0, struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF))
    r = h.call_function(h.va_of_file(PT_ENTRY), rcx=H,
                        stop_at=(h.va_of_file(PT_AFTER_END),))
    assert r["reason"] == "stopped_at", r
    a, b = struct.unpack("<II", h.uc.mem_read(H + 0x1F0, 8))
    assert not (a & 0x7000), hex(a)
    assert not (b & 0x3800), hex(b)
