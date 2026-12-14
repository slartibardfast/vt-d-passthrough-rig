"""The vddci dependency asserts, suppressed at function level (plan/0012#the-thermal-and-uninitialization-deltas).

`FUN_00108e0c` compares the single-entry VDDCI dependency table with the boot state and prints a
diagnostic (then int3s under a debug flag) when they differ. On this card's ROM they differ by data,
so the asserts fire every boot. The delta turns the two `JZ` skips into `JMP`, which cannot be
observed from a manifest alone - so it is observed here: the printer runs on the base image and does
not run on the candidate.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import emulate

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "thermal-deps.sys")
BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")

ENTRY_FILE = 0xF840C          # VA 0x108e0c
STOP_FILE = 0xF8509           # VA 0x108f09, after both asserts
PRINTER = 0x000DA694
MEMSET = 0x000D52B0
LOOKUP = 0x001084D4           # returns a pointer the function writes through later
WALKER = 0x000E7A10


def run(path):
    if not os.path.exists(path):
        pytest.skip("image not on this machine")
    h = emulate.Harness(open(path, "rb").read())
    h.bind_imports()
    calls = []
    h.stub_function(PRINTER, lambda regs: calls.append(1) or 0)
    h.stub_function(MEMSET, lambda regs: 0)
    h.stub_function(LOOKUP, lambda regs: emulate.SCRATCH_BASE + 0x3000)
    h.stub_function(WALKER, lambda regs: 1)
    hwmgr = emulate.SCRATCH_BASE
    h.write_bytes(hwmgr, bytes(0x1000))
    h.write_bytes(hwmgr + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x800))
    h.write_bytes(hwmgr + 0x48, struct.pack("<Q", emulate.SCRATCH_BASE + 0x1000))
    h.write_bytes(hwmgr + 0x70, struct.pack("<Q", emulate.SCRATCH_BASE + 0x4000))
    h.write_bytes(emulate.SCRATCH_BASE + 0x1000, bytes(0x1000))      # the private struct
    # one-entry table whose clk/v differ from the boot state
    h.write_bytes(emulate.SCRATCH_BASE + 0x4000, struct.pack("<III", 1, 0x1234, 0x567))
    r = h.call_function(h.va_of_file(ENTRY_FILE), rcx=hwmgr, rdx=0,
                        r8=emulate.SCRATCH_BASE + 0x5000,
                        stop_at=(h.va_of_file(STOP_FILE),))
    return r, calls


def test_the_base_image_takes_the_assert_path():
    r, calls = run(BASE)
    assert r["reason"] == "stopped_at", r
    assert calls, "the base image should have printed the dependency diagnostic"


def test_the_candidate_takes_no_assert_path():
    r, calls = run(CANDIDATE)
    assert r["reason"] == "stopped_at", r
    assert calls == [], "the patched skips must not reach the printer"
