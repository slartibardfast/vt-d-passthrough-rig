"""The load-time witness site (plan/0012#the-smc-load-boots).

The load identity can only be read while the firmware is still held: the uploader copies every
dword through the `0x81` port with the `0x90` upload-enable bit set, and only clears that bit
*after* the loop. A break at the caller's return is too late - the first witness boot proved it
by reading a rewritten image - so the site is inside `CIslands_UploadSMCFirmware`, at the
`MOV EDX, 0x90` that follows the copy loop and precedes the latch clear.

Derived from the driver, not carried:

  - the copy loop ends in a `JNZ` back to its head;
  - the next instruction is `MOV EDX, 0x90` (BA 90 00 00 00), then a call to PHM_ReadRegister;
  - the following block reads that value, clears bit 0 and writes it back through
    PHM_WriteRegister - which is the latch clear, the moment the firmware is released.

Exactly one such site may exist. The packed `.text` maps by `file = VA - 0x10a00` (pinned by the
guard's own patched immediate and by the guard's call site).
"""
import json
import os

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")
MANIFEST = os.path.join(RIG, "fixtures", "graft", "manifest-smc-load-witness.json")

TEXT_DELTA = 0x10A00
UPLOADER_VA = 0x12BB30
READ_ACCESSOR_VA = 0x0E8358
WRITE_ACCESSOR_VA = 0x0E83B0
LATCH_REG = 0x90
COPY_REG = 0x81


def blob():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the candidate is not built on this machine")
    return open(CANDIDATE, "rb").read()


def sites(b):
    """Every `(VA, file)` where MOV EDX,0x90 follows a JNZ, i.e. a latch read after a loop."""
    found = []
    needle = b"\xba" + LATCH_REG.to_bytes(4, "little")
    start = 0
    while True:
        i = b.find(needle, start)
        if i < 0:
            break
        va = i + TEXT_DELTA
        # the loop-exit jump sits within a few bytes before, and the read call within a few after
        before = b[max(0, i - 4):i]
        after = b[i + 5:i + 16]
        if len(before) >= 2 and before[-2] == 0x75 and b"\xe8" in after:
            found.append((va, i))
        start = i + 1
    return found


def test_exactly_one_latch_read_follows_the_copy_loop():
    b = blob()
    found = [s for s in sites(b) if s[0] > UPLOADER_VA]
    assert len(found) == 1, "expected one post-loop latch read, got %r" % (found,)
    va, _ = found[0]
    assert va == 0x12BC1E, hex(va)


def test_the_site_precedes_the_latch_clear():
    """The instruction after the site calls the read accessor; the clear follows a few bytes on."""
    b = blob()
    va, f = [s for s in sites(b) if s[0] > UPLOADER_VA][0]
    after = b[f + 5:f + 45]
    # mov rcx, rsi ; call PHM_ReadRegister ; mov edx,0x90 ; mov rcx,rsi ; and eax,~1 ; mov r8d,eax ; call
    assert after[0:3] == b"\x48\x8b\xce", after.hex(" ")
    rel = int.from_bytes(after[4:8], "little", signed=True)
    assert (va + 13 + rel) & 0xFFFFFFFFFFFFFFFF == READ_ACCESSOR_VA
    clear = after.find(b"\xba" + LATCH_REG.to_bytes(4, "little"))
    assert clear > 0, "the latch clear must follow the site"
    call = after.find(b"\xe8", clear)
    rel2 = int.from_bytes(after[call + 1:call + 5], "little", signed=True)
    assert (va + 5 + call + 5 + rel2) & 0xFFFFFFFFFFFFFFFF == WRITE_ACCESSOR_VA


def test_the_witness_manifest_patches_that_byte_and_nothing_else():
    ops = json.load(open(MANIFEST))["ops"]
    patches = [o for o in ops if o["op"] == "patch"]
    assert [(o["at"], o["bytes"]) for o in patches] == [(0x11B21E, "cc")]
    assert any(o["op"] == "pe-checksum" for o in ops)
