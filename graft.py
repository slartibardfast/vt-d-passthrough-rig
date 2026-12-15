#!/usr/bin/env python3
"""graft.py - the campaign's graft builder (plan/0006 #graft-builder).

Applies a recorded transformation manifest to a base driver image and emits
the patched image plus a sha256 digest that binds it. Spec: specs/patch.allium.

Usage:
    graft.py <base-image> <manifest.json> <output-image>

The manifest:
    {"ops": [
       {"op": "fill",  "at": N, "size": M, "donor": "path", "donor_at": K},
       {"op": "patch", "at": N, "bytes": "hex"},
       {"op": "add-section", "name": ".graft", "donor": "path",
        "donor_at": K, "size": M}
    ]}

Ops apply in order. Fills copy donor bytes byte-exact (the SMC slot law).
The builder never resizes the image except through add-section, the one
resize contract: it appends exactly one code section after the last section
(donor bytes as raw data, one new section-table entry, SizeOfImage grown),
so transplanted functions have a place to land. A fill or patch never
resizes. Any range violation is a loud rejection (GraftRangeError) with no
output written.
"""
import hashlib
import struct
import os
import json
import sys


class GraftRangeError(Exception):
    """A manifest operation addresses memory outside its image."""


class GraftEmptyManifestError(Exception):
    """A manifest with no operations is rejected, not silently applied."""


def pe_checksum(data):
    """The PE checksum, amd_checksum form (stagec.py) - the algorithm the
    campaign's Stage-E build used and the XP loader accepted: sum all 16-bit
    words (the checksum field zeroed), add the odd tail byte, fold the carry
    at the end, then add the file length as an unmasked 32-bit term."""
    d = bytearray(data)
    pe = struct.unpack_from("<I", d, 0x3C)[0]
    csum_off = pe + 88                       # pe + 24 + 0x40: PE32+ CheckSum
    d[csum_off:csum_off + 4] = b"\0\0\0\0"
    n = len(d)
    u = 0
    for i in range(n // 2):
        u += struct.unpack_from("<H", d, i * 2)[0]
    if n % 2:
        u += d[-1]
    while u >> 16:
        u = (u & 0xFFFF) + (u >> 16)
    u = (u + n) & 0xFFFFFFFF
    return u


def recompute_pe_checksum(out):
    """Write the recomputed checksum into the image's optional header."""
    out = bytearray(out)
    pe = struct.unpack_from("<I", out, 0x3C)[0]
    csum = pe_checksum(bytes(out))
    struct.pack_into("<I", out, pe + 88, csum)
    return bytes(out)


def align_up(n, boundary):
    return (n + boundary - 1) // boundary * boundary


def _pe_layout(data):
    """The PE32/PE32+ fields add-section needs: (pe, nsec, opt, secoff,
    file_align, sect_align, size_of_headers, size_of_image, sections)."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise GraftRangeError("add-section: the image carries no PE signature")
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    opt = pe + 24
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic not in (0x10B, 0x20B):
        raise GraftRangeError("add-section: unknown optional-header magic 0x%x" % magic)
    file_align = struct.unpack_from("<I", data, opt + 36)[0]
    sect_align = struct.unpack_from("<I", data, opt + 32)[0]
    size_of_headers = struct.unpack_from("<I", data, opt + 60)[0]
    size_of_image = struct.unpack_from("<I", data, opt + 56)[0]
    secoff = opt + optsz
    sections = []
    for i in range(nsec):
        o = secoff + i * 40
        name = bytes(data[o:o + 8]).rstrip(b"\0").decode("ascii", "replace")
        vsz, va, rsz, ro = struct.unpack_from("<IIII", data, o + 8)
        sections.append((name, va, vsz, ro, rsz))
    return pe, nsec, opt, secoff, file_align, sect_align, size_of_headers, size_of_image, sections


def apply_add_section(out, i, op, donors):
    """Append one code section whose raw data is the donor's bytes.

    The one resize contract: donor bytes [donor_at, donor_at+size) land as
    the new section's raw data (zero-padded to FileAlignment); the section
    table gains exactly one entry (loud rejection when the table has no free
    slot); VirtualAddress continues after the last section; SizeOfImage
    grows to cover it. Characteristics are CNT_CODE|MEM_EXECUTE|MEM_READ.
    """
    name = op.get("name", ".graft")
    if not name or len(name.encode()) > 8:
        raise GraftRangeError("op %d: section name %r is empty or longer than 8 bytes" % (i, name))
    size = int(str(op["size"]), 0)
    donor_at = int(str(op["donor_at"]), 0)
    donor = donors[op["donor"]]
    if size <= 0:
        raise GraftRangeError("op %d: add-section size %d is not positive" % (i, size))
    if donor_at < 0 or donor_at + size > len(donor):
        raise GraftRangeError(
            "op %d: section donor range [%d, %d) outside %s (%d bytes)"
            % (i, donor_at, donor_at + size, op["donor"], len(donor)))
    out = bytearray(out)
    pe, nsec, opt, secoff, file_align, sect_align, size_of_headers, _size_of_image, sections = \
        _pe_layout(bytes(out))
    table_end = secoff + (nsec + 1) * 40
    if table_end > size_of_headers:
        raise GraftRangeError(
            "op %d: the section table has no free slot (%d entries end at %d, SizeOfHeaders %d)"
            % (i, nsec + 1, table_end, size_of_headers))
    new_va = align_up(max((va + max(vsz, rsz) for _n, va, vsz, _ro, rsz in sections), default=0),
                      sect_align)
    raw = bytes(donor[donor_at:donor_at + size])
    raw_sz = align_up(size, file_align)
    ro = align_up(len(out), file_align)
    out += b"\0" * (ro - len(out))
    out += raw + b"\0" * (raw_sz - size)
    hdr = bytearray(40)
    hdr[0:len(name.encode())] = name.encode()
    struct.pack_into("<IIIIII", hdr, 8, size, new_va, raw_sz, ro, 0, 0)
    struct.pack_into("<I", hdr, 36, 0x60000020)  # Characteristics at 36: CNT_CODE|MEM_EXECUTE|MEM_READ
    out[secoff + nsec * 40:secoff + (nsec + 1) * 40] = hdr
    struct.pack_into("<H", out, pe + 6, nsec + 1)
    struct.pack_into("<I", out, opt + 56,
                     align_up(new_va + align_up(size, sect_align), sect_align))
    return out


def apply_manifest(base, manifest, donors):
    """Apply the manifest to base bytes; return the patched bytes.

    donors: {name: bytes}. Raises GraftRangeError / GraftEmptyManifestError.
    """
    ops = manifest.get("ops")
    if not ops:
        raise GraftEmptyManifestError("manifest carries no operations")
    out = bytearray(base)
    for i, op in enumerate(ops):
        if op["op"] == "pe-checksum":
            out = bytearray(recompute_pe_checksum(bytes(out)))
            continue
        if op["op"] == "add-section":
            out = bytearray(apply_add_section(bytes(out), i, op, donors))
            continue
        at = int(str(op["at"]), 0)   # accepts 1042612, "1154364" or "0x119d3c"
        if op["op"] == "fill":
            size = op["size"]
            if at < 0 or size < 0 or at + size > len(out):
                raise GraftRangeError(
                    "op %d: fill range [%d, %d) outside base (%d bytes)"
                    % (i, at, at + size, len(out)))
            donor = donors[op["donor"]]
            donor_at = op["donor_at"]
            if donor_at < 0 or donor_at + size > len(donor):
                raise GraftRangeError(
                    "op %d: donor range [%d, %d) outside %s (%d bytes)"
                    % (i, donor_at, donor_at + size, op["donor"], len(donor)))
            out[at:at + size] = donor[donor_at:donor_at + size]
        elif op["op"] == "patch":
            patch = bytes.fromhex(op["bytes"])
            if at < 0 or at + len(patch) > len(out):
                raise GraftRangeError(
                    "op %d: patch range [%d, %d) outside base (%d bytes)"
                    % (i, at, at + len(patch), len(out)))
            out[at:at + len(patch)] = patch
        else:
            raise GraftRangeError("op %d: unknown op %r" % (i, op["op"]))
    return bytes(out)


def digest_of(data):
    return hashlib.sha256(data).hexdigest()


def main(argv):
    if len(argv) != 4:
        print("usage: graft.py <base-image> <manifest.json> <output-image>",
              file=sys.stderr)
        return 2
    base_path, manifest_path, out_path = argv[1:4]
    base = open(base_path, "rb").read()
    mdir = os.path.dirname(os.path.abspath(manifest_path))
    manifest = json.load(open(manifest_path))
    donors = {}
    for op in manifest.get("ops", []):
        name = op.get("donor")
        if name and name not in donors:
            p = name if os.path.isabs(name) else os.path.join(mdir, name)
            donors[name] = open(p, "rb").read()
    try:
        out = apply_manifest(base, manifest, donors)
    except (GraftRangeError, GraftEmptyManifestError) as e:
        print("REJECTED: %s" % e, file=sys.stderr)
        return 1
    with open(out_path, "wb") as f:
        f.write(out)
    dgst = digest_of(out)
    with open(out_path + ".sha256", "w") as f:
        f.write(dgst + "\n")
    print("applied %d ops -> %s (%d bytes, sha256 %s)"
          % (len(manifest["ops"]), out_path, len(out), dgst))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
