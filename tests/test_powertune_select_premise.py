"""The Q2 first delta's premise: our powertune select has no Hawaii case.

`PhwCIslands_InitializePowerTuneDefaults` (VA 0x12A73C) reads the DID from `[hwmgr+4]`, subtracts
0x6640 and switches on the difference; every CI DID it knows is inside that span, our own card's
0x67B0 is not in the chain, and the fall-through stores the Bonaire table and raises the
`Unknown C.I. Device ID` assert (`cislands_powertune.c[0xd1]`, census `[209]`).

This pins the premise, not a proposed patch: the delta has to *add* the Hawaii case, and the test
would fail the day someone adds one without updating the delta's expectation.
"""
import os

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")

SELECT_VA = 0x12A73C
SELECT_FILE = SELECT_VA - 0x10A00
BODY = 0x220

CI_BASE = 0x6640
HAWAII_DIDS = (0x67B0, 0x67B1, 0x67B8, 0x67B9, 0x67BA, 0x67BE)


def body():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the candidate is not built on this machine")
    return open(CANDIDATE, "rb").read()[SELECT_FILE:SELECT_FILE + BODY]


def test_the_select_keys_on_did_minus_ci_base():
    """MOV EAX,[RCX+4] ; SUB EAX,0x6640 - the chain is a difference switch, not a DID table."""
    b = body()
    assert b[8:11] == bytes.fromhex("8b4104"), b[:16].hex(" ")
    assert b[19:24] == b"\x2d" + CI_BASE.to_bytes(4, "little"), b[:32].hex(" ")


def test_no_hawaii_did_is_in_the_chain():
    b = body()
    present = [hex(d) for d in HAWAII_DIDS if d.to_bytes(4, "little") in b]
    assert present == [], "a Hawaii DID already appears in the select: %r" % (present,)
