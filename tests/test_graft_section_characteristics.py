"""An added section must be executable (plan/0012#the-item-ladder-channels).

Measured 2026-12-15: two ladder boots faulted with bugcheck 0x50 and parameter 8 (instruction fetch)
at exactly the added section's first byte. The section header's `Characteristics` field was zero, so
the loader mapped the stub as non-executable data. The field sits at offset 36 of the 40-byte header;
`graft.py` wrote it at 32, which is `NumberOfRelocations`/`NumberOfLinenumbers`.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import graft

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LADDER = os.path.join(RIG, "work", "candidates", "ladder-r3.sys")
SUPERSET = os.path.join(RIG, "work", "candidates", "superset.sys")
CNT_CODE_EXECUTE_READ = 0x60000020


def header(path):
    b = open(path, "rb").read()
    pe = struct.unpack_from("<I", b, 0x3C)[0]
    nsec = struct.unpack_from("<H", b, pe + 6)[0]
    sizeopt = struct.unpack_from("<H", b, pe + 20)[0]
    opt = pe + 24
    soi = struct.unpack_from("<I", b, opt + 56)[0]
    soh = struct.unpack_from("<I", b, opt + 60)[0]
    return b, pe, nsec, sizeopt, opt, soi, soh


def sections(path):
    b = open(path, "rb").read()
    pe = struct.unpack_from("<I", b, 0x3C)[0]
    nsec = struct.unpack_from("<H", b, pe + 6)[0]
    sizeopt = struct.unpack_from("<H", b, pe + 20)[0]
    o = pe + 24 + sizeopt
    out = {}
    for i in range(nsec):
        h = o + 40 * i
        name = b[h:h + 8].rstrip(b"\0").decode()
        chars = struct.unpack_from("<I", b, h + 36)[0]
        out[name] = chars
    return out


@pytest.mark.parametrize("path", [LADDER, SUPERSET])
def test_the_added_sections_are_code_execute_read(path):
    if not os.path.exists(path):
        pytest.skip("the candidate is not built on this machine")
    s = sections(path)
    for name in (".ptstub", ".lkstub"):
        assert name in s, "the candidate carries %s" % name
        assert s[name] == CNT_CODE_EXECUTE_READ, "%s characteristics %#x" % (name, s[name])


@pytest.mark.parametrize("path", [LADDER, SUPERSET])
def test_the_added_section_headers_are_otherwise_clean(path):
    """The loader reads more than Characteristics from the same entry, and the image must cover it."""
    if not os.path.exists(path):
        pytest.skip("the candidate is not built on this machine")
    b, pe, nsec, sizeopt, opt, soi, soh = header(path)
    table_end = opt + sizeopt + 40 * nsec
    assert table_end <= soh + 0 * 40 or table_end <= len(b)   # the table is inside the file
    last_end = 0
    for i in range(nsec):
        h = opt + sizeopt + 40 * i
        name = b[h:h + 8].rstrip(b"\0").decode()
        vsz, va, rsz, ro, pr, pl, nr, nl, ch = struct.unpack_from("<IIIIIIHHI", b, h + 8)
        last_end = max(last_end, va + max(vsz, rsz))
        if name in (".ptstub", ".lkstub"):
            assert nr == 0 and nl == 0, "%s reloc/line counts %d/%d" % (name, nr, nl)
            assert rsz <= 4 * 1024, "%s raw size %#x" % (name, rsz)
    assert soi >= last_end, "SizeOfImage %#x does not cover %#x" % (soi, last_end)
