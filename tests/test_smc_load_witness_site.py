"""The load-time witness site (plan/0012#the-smc-load-boots).

Q1's load identity can only be read at one moment: the uploader's return, before the
firmware starts writing its own SRAM. The site is derived from the driver, not guessed:

  - the accept path calls CIslands_UploadSMCFirmware (VA 0x12bb30) from VA 0x10b122, which is
    file 0xfa722 in this packed image (the .text delta is pinned by the guard's own patched
    immediate: VA 0x10b10e is file 0xfa70e, so file = VA - 0x10a00);
  - the instruction at file 0xfa727 is `MOV EAX, 1` - the accept path taken, the uploader
    returned;
  - the witness manifest patches that byte with int3 and nothing else.

A wrong address here spends a card session and, worse, reads the wrong instruction. The
orphan `manifest-upload-int3.json` at file 0xfe9b4 is not this site: that offset lies in an
unrelated function, which is why this test derives the site instead of trusting a carried
number.
"""
import json
import os

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")
MANIFEST = os.path.join(RIG, "fixtures", "graft", "manifest-smc-load-witness.json")

GUARD_CALL_FILE = 0xFA722          # E8 rel32, call CIslands_UploadSMCFirmware
RETURN_FILE = 0xFA727              # MOV EAX,1, reached only when the uploader accepted
UPLOADER_VA = 0x12BB30
CALL_RETURN_VA = 0x10B127

import pytest


def blob():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the candidate is not built on this machine")
    return open(CANDIDATE, "rb").read()


def test_the_call_at_the_witness_site_targets_the_uploader():
    b = blob()
    assert b[GUARD_CALL_FILE] == 0xE8, "the site must hold a rel32 call"
    rel = int.from_bytes(b[GUARD_CALL_FILE + 1:GUARD_CALL_FILE + 5], "little", signed=True)
    assert (CALL_RETURN_VA + rel) & 0xFFFFFFFFFFFFFFFF == UPLOADER_VA
    assert RETURN_FILE + 0x10A00 == CALL_RETURN_VA, "the .text delta must stay pinned"


def test_the_return_is_the_accept_path_instruction():
    b = blob()
    assert b[RETURN_FILE:RETURN_FILE + 5] == b"\xb8\x01\x00\x00\x00", "expected MOV EAX,1"
    assert RETURN_FILE + 0x10A00 == CALL_RETURN_VA


def test_the_witness_manifest_patches_that_byte_and_nothing_else():
    ops = json.load(open(MANIFEST))["ops"]
    patches = [o for o in ops if o["op"] == "patch"]
    assert [(o["at"], o["bytes"]) for o in patches] == [(RETURN_FILE, "cc")]
    assert any(o["op"] == "pe-checksum" for o in ops)
