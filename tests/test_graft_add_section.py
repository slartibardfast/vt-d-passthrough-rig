"""The add-section op: the builder's one resize contract (specs/patch.allium).

The fixture is a synthetic PE32+ built in this file - a valid enough image
for the section table and extent fields the op touches, with none of the
campaign's real images involved. The spec's contract: the section appends
after the last section, the table gains one entry, SizeOfImage covers the
growth, the donor bytes land byte-exact, and a bad donor range is a loud
rejection.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import graft

FILE_ALIGN = 0x200
SECT_ALIGN = 0x1000


def align_up(n, b):
    return (n + b - 1) // b * b


def synthetic_pe32plus(nsections=2, size_of_headers=0x400):
    """A minimal PE32+ image: headers, then nsections code sections."""
    dos = bytearray(0x80)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x80)
    pe = bytearray(24 + 112 + 16 * 8)   # sig+COFF+PE32+ optional header+16 slots
    pe[0:4] = b"PE\0\0"
    struct.pack_into("<H", pe, 4 + 2, nsections)          # NumberOfSections
    opt = 24
    struct.pack_into("<H", pe, 4 + 16, 240)               # SizeOfOptionalHeader (COFF + 16)
    struct.pack_into("<H", pe, opt, 0x20B)                # PE32+
    struct.pack_into("<Q", pe, opt + 24, 0x140000000)     # ImageBase, qword in PE32+
    struct.pack_into("<I", pe, opt + 32, SECT_ALIGN)
    struct.pack_into("<I", pe, opt + 36, FILE_ALIGN)
    struct.pack_into("<I", pe, opt + 56, 0)               # SizeOfImage, set below
    struct.pack_into("<I", pe, opt + 60, size_of_headers)
    headers = bytearray(size_of_headers)
    headers[0:len(dos)] = dos
    headers[0x80:0x80 + len(pe)] = pe
    body = bytearray()
    va = SECT_ALIGN
    for i in range(nsections):
        raw = bytes([0x90 + i]) * FILE_ALIGN
        h = bytearray(40)
        h[0:6] = (".s%d" % i).encode()
        struct.pack_into("<IIIIII", h, 8, FILE_ALIGN, va, FILE_ALIGN,
                         size_of_headers + len(body), 0, 0)
        struct.pack_into("<I", h, 32, 0x60000020)
        off = 0x80 + 24 + 240 + i * 40
        headers[off:off + 40] = h
        body += raw
        va += SECT_ALIGN
    struct.pack_into("<I", headers, 0x80 + 24 + 56, align_up(va, SECT_ALIGN))
    return bytes(headers) + bytes(body)


DONOR = bytes(range(256))


def apply(out, ops):
    return graft.apply_manifest(synthetic_pe32plus(), {"ops": ops}, {"donor": DONOR})


def test_add_section_appends_and_resizes():
    base = synthetic_pe32plus()
    ops = [{"op": "add-section", "name": ".graft", "donor": "donor", "donor_at": 0, "size": 100}]
    out = apply(base, ops)
    assert len(out) > len(base)
    pe, nsec, opt, secoff, fa, sa, soh, soi, sections = graft._pe_layout(out)
    assert nsec == 3
    assert sections[-1][0] == ".graft"
    name, va, vsz, ro, rsz = sections[-1]
    assert vsz == 100 and rsz == align_up(100, FILE_ALIGN)
    assert out[ro:ro + 100] == DONOR[:100]
    assert out[ro + 100:ro + rsz] == b"\0" * (rsz - 100)
    recorded_soi = struct.unpack_from("<I", out, opt + 56)[0]
    assert recorded_soi == align_up(va + align_up(100, SECT_ALIGN), SECT_ALIGN)
    table_end = secoff + nsec * 40
    assert table_end <= soh


def test_add_section_size_grows_by_aligned_extent():
    base = synthetic_pe32plus()
    ops = [{"op": "add-section", "name": ".graft", "donor": "donor", "donor_at": 0, "size": 100}]
    out = apply(base, ops)
    pe, nsec, opt, secoff, fa, sa, soh, soi, sections = graft._pe_layout(out)
    _n2, va, vsz, _ro, rsz = sections[-1]
    assert len(out) == align_up(len(base), FILE_ALIGN) + rsz


def test_add_section_rejects_donor_range_outside():
    with pytest.raises(graft.GraftRangeError):
        apply(synthetic_pe32plus(),
              [{"op": "add-section", "name": ".graft", "donor": "donor",
                "donor_at": 200, "size": 100}])


def test_add_section_rejects_full_section_table():
    with pytest.raises(graft.GraftRangeError):
        graft.apply_manifest(synthetic_pe32plus(nsections=15),
                             {"ops": [{"op": "add-section", "name": ".graft", "donor": "donor",
                                       "donor_at": 0, "size": 8}]}, {"donor": DONOR})


def test_add_section_then_patch_inside_section():
    base = synthetic_pe32plus()
    sec = {"op": "add-section", "name": ".graft", "donor": "donor", "donor_at": 0, "size": 256}
    out1 = apply(base, [sec])
    _pe, _nsec, _opt, _secoff, _fa, _sa, _soh, _soi, sections = graft._pe_layout(out1)
    ro = sections[-1][3]
    out2 = graft.apply_manifest(out1, {"ops": [{"op": "patch", "at": ro + 16, "bytes": "deadbeef"}]}, {})
    assert out2[ro + 16:ro + 20] == bytes.fromhex("deadbeef")
    assert len(out2) == len(out1)


def test_add_section_then_checksum_validates():
    base = synthetic_pe32plus()
    ops = [{"op": "add-section", "name": ".graft", "donor": "donor", "donor_at": 0, "size": 100},
           {"op": "pe-checksum"}]
    out = apply(base, ops)
    pe = struct.unpack_from("<I", out, 0x3C)[0]
    stored = struct.unpack_from("<I", out, pe + 88)[0]
    assert stored == graft.pe_checksum(out)
    assert stored == struct.unpack_from("<I", out, pe + 88)[0]
