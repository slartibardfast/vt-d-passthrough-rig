#!/usr/bin/env python3
"""The SMC slot container: the descriptor the miniport's loader reads, parsed
from both drivers that carry it (plan/0012#the-donor-repacked-in-the-slot-
container-format).

One shape, measured on both sides:

    +0x00 count    u32  the sections that follow (1; the uploader requires one)
    +0x04 reserved u32  zero in both
    +0x08 load     u32  the SRAM address the payload lands at (0x20000)
    +0x0C size     u32  payload bytes
    +0x10 source   u32  where the loader reads the payload: a VA into .data
                        for ours (a runtime-filled buffer, packed file
                        0x319F20); container + 0x40 for the Win7 donor, whose
                        payload is packaged right after the head
    +0x14..+0x3F        zero padding
    +0x40 script   (tag u32, value u32) pairs, tags ascending from 0x70 -
                        ours only (36 pairs to +0x160); the donor's payload
                        begins at +0x40 instead, so its container carries no
                        script

Measured: the base slot at file 0x339D10 (VA 0x34BF10) in stageE and in the
C-E combined candidate, and the donor's at file 0xd16080 (VA 0xd7f280) in the
Win7 x64 driver. That donor is Iceland's image, not Hawaii's (corrected 2026-12-29 by its
version word); Win7's Hawaii container is at VA 0xdb2a90, version 0x0F0F00. The uploader reads count, load, size and source from it:
emulation-gate's copy check pins size at +0xC and source at +0x10 and runs the
real uploader on both. The script's offset corrects the notes' second pass,
which placed it at +0x50; the first pair sits at +0x40.
"""
import struct

# The ucode's own version word: big-endian at payload +0x14, chip in bits 16..23. Linux's image
# headers carry the same number (bonaire 0x0B2300, hawaii 0x0F1500, topaz (Iceland) 0x101000).
CHIPS = {0x0B: "bonaire", 0x0F: "hawaii", 0x10: "iceland"}

HEAD = 0x40  # the head's extent; the script (ours) or the payload (the donor) follows


def version_of(payload):
    return struct.unpack_from(">I", payload, 0x14)[0]


def chip_of(payload):
    """The chip an SMC payload was built for, or None when its version names none we know."""
    return CHIPS.get((version_of(payload) >> 16) & 0xFF)


def parse(image, off, extent):
    """The container's fields from the image: the five head words and the
    script's (tag, value) pairs within the extent. The script's run is the
    measured one - tags ascending from 0x70 - and the extent bounds it, so a
    changed image shows up as a changed pin rather than a silent read."""
    count, reserved, load, size, source = struct.unpack_from("<IIIII", image, off)
    script = []
    p = off + HEAD
    prev = 0x6F
    while p + 8 <= off + extent:
        tag, val = struct.unpack_from("<II", image, p)
        if tag < prev or tag > 0xFF:
            break
        script.append((tag, val))
        prev = tag
        p += 8
    return {"count": count, "reserved": reserved, "load": load, "size": size,
            "source": source, "script": script, "extent": extent}


def serialize(fields):
    """The container's bytes: the head, the zero padding, the script pairs,
    zero padding to the extent."""
    out = bytearray(fields["extent"])
    struct.pack_into("<IIIII", out, 0, fields["count"], fields["reserved"],
                     fields["load"], fields["size"], fields["source"])
    p = HEAD
    for tag, val in fields["script"]:
        struct.pack_into("<II", out, p, tag, val)
        p += 8
    return bytes(out)


def repack(payload, load=0x20000, source=HEAD):
    """The donor's payload in the loader's format: the head naming it and the
    payload packaged at +0x40, the packaged-copy form the loader reads. The
    source names the payload's offset within the container; a placed artifact
    passes the payload's VA instead."""
    out = bytearray(HEAD + len(payload))
    struct.pack_into("<IIIII", out, 0, 1, 0, load, len(payload), source)
    out[HEAD:] = payload
    return bytes(out)


if __name__ == "__main__":
    import sys
    print(__doc__)
    sys.exit(0)
