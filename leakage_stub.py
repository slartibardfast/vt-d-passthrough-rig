#!/usr/bin/env python3
"""leakage_stub.py - fill the vddc-leakage table our driver leaves empty.

`PhwCIslands_PatchWithVddcLeakage` (`FUN_00110294`) maps an EVV id (0xff..0x106) through three
fields of the hwmgr private struct: count at `+0x378`, keys at `+0x37A`, values at `+0x38A`. The
struct is allocated and memset in `FUN_000ff598`, and **nothing writes the count**, so the lookup
never runs and `cislands_hwmgr.c[6696]` asserts on every call (42 lines per boot).

The fill is a stub patched into the call at `VA 0xFF603` - the second allocation, which is after the
memset (filling before it would be zeroed) and where `RBX` still holds the hwmgr and `RDX` holds the
allocation size. The stub saves RDX, writes the count/keys/values, restores RDX, and jumps to the
call's original target so the allocation proceeds and returns to `0xFF608`.

Values are the ROM's CAC leakage table (PowerPlay table `+0x4E` = `usCACLeakageTableOffset` `0x132`,
eight records of `{usVddc1, usVddc2, usVddc3}`); the first column is the vddc ladder, which is what
the id-keyed table carries. The column is a parameter so a later reading of Win7's EVV parser can
change it in one place.
"""
import struct

FILL_CALL_FILE = 0xEEC03       # VA 0xFF603: `call 0xD5314`, after the memset
FILL_CALL_TARGET = 0x0D5314    # the allocation the stale call must still perform
CTX_COUNT = 0x378
CTX_KEYS = 0x37A
CTX_VALUES = 0x38A
BOUND = 0xFF00

# The ROM's CAC leakage table (0xA6B4: ucNumEntries 8, records of 6 bytes), first column.
HAWAII_LEAKAGE = (968, 1062, 1068, 1100, 1156, 1200, 1250, 1287)


def _words(base, off, values):
    out = bytearray()
    for i, v in enumerate(values):
        assert 0 <= v <= 0xFFFF, v
        out += b"\x66\xc7\x82" + struct.pack("<I", off + 2 * i) + struct.pack("<H", v)
    return bytes(out)


def build(base_va, resume=FILL_CALL_TARGET, values=HAWAII_LEAKAGE):
    # Win7's EVV loop (PhwIceland_GetEVVVoltages) keys the same count/ids/values table by
    # 0xFF01..0xFF08, and our caller (FUN_001103a4) passes the second field of each dependency
    # pair, which carries that id. 0xFF..0x106 was the wrong id space.
    keys = tuple(0xFF01 + i for i in range(len(values)))
    assert all(v <= BOUND for v in values), "a value above 0xff00 would assert"
    code = bytearray()
    code += b"\x52"                                      # push rdx (the allocation size)
    code += b"\x48\x8b\x53\x48"                          # mov rdx, [rbx+0x48]
    code += b"\x66\xc7\x82" + struct.pack("<I", CTX_COUNT) + struct.pack("<H", len(keys))
    code += _words(base_va, CTX_KEYS, keys)
    code += _words(base_va, CTX_VALUES, values)
    code += b"\x5a"                                      # pop rdx
    pos = len(code)
    code += b"\xe9\x00\x00\x00\x00"                      # jmp the original call target
    struct.pack_into("<i", code, pos + 1, resume - (base_va + pos + 5))
    return bytes(code)


if __name__ == "__main__":
    blob = build(0x200000)
    print("stub bytes:", len(blob))
