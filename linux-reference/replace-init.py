#!/usr/bin/env python3
"""Replace the init entry of mkinitcpio's image with the reference guest's.

mkinitcpio's image is an early uncompressed cpio archive followed by a zstd-compressed one,
and the kernel boots that layout as it is. Appending a third archive after it was measured
failing on kernel 7.3.6 ("Initramfs unpacking failed: invalid magic at start of compressed
archive"), so this reads the image the way the kernel does (the uncompressed entries, then the
decompressed stream), drops the base hook's init entry and the trailers, appends the
reference's entry and one trailer, and writes a single uncompressed archive. The newc format
is six magic bytes, thirteen 8-digit hex fields, the name, and the data, with the name and the
data each padded to four bytes.

Usage: replace-init.py <base.img> <file> <name-in-archive> [<file> <name-in-archive> ...]
       (writes the archive to stdout; each later pair adds a file under its guest name, plan/0011)
"""
import os
import subprocess
import sys
import tempfile

ZSTD = b"\x28\xb5\x2f\xfd"


def field(value):
    return b"%08X" % value


def entry(name, data, mode):
    raw_name = name.encode() + b"\0"
    out = b"070701" + b"".join(field(v) for v in (
        1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw_name), 0)) + raw_name
    out += b"\0" * (-len(out) % 4)
    out += data
    return out + b"\0" * (-len(out) % 4)


def entries(blob):
    """Yield (name, start, end) for every entry of the uncompressed newc archives in blob."""
    pos = 0
    while pos + 110 <= len(blob):
        if blob[pos:pos + 6] != b"070701":
            if blob[pos:pos + 4] == b"\0\0\0\0":
                pos += 4
                continue
            raise SystemExit("unexpected bytes at 0x%x of the cpio stream" % pos)
        f = lambda i: int(blob[pos + 6 + 8 * i:pos + 14 + 8 * i], 16)
        size, namesize = f(6), f(11)
        name = blob[pos + 110:pos + 110 + namesize - 1].decode()
        data_at = pos + 110 + namesize
        data_at += -data_at % 4
        end = data_at + size
        end += -end % 4
        yield name, pos, end
        pos = end


def early_end(blob):
    """Offset just past the early uncompressed archive's trailer entry."""
    pos = 0
    while pos + 110 <= len(blob) and blob[pos:pos + 6] == b"070701":
        f = lambda i: int(blob[pos + 6 + 8 * i:pos + 14 + 8 * i], 16)
        size, namesize = f(6), f(11)
        data_at = pos + 110 + namesize
        data_at += -data_at % 4
        end = data_at + size
        end += -end % 4
        if blob[pos + 110:pos + 110 + namesize - 1] == b"TRAILER!!!":
            return end
        pos = end
    raise SystemExit("no early uncompressed cpio trailer in the image")


def main(argv):
    if len(argv) < 4 or len(argv) % 2:
        print("usage: replace-init.py <base.img> <file> <name-in-archive> [<file> <name> ...]", file=sys.stderr)
        return 2
    base, data, name = open(argv[1], "rb").read(), open(argv[2], "rb").read(), argv[3]
    extra = [(open(argv[i], "rb").read(), argv[i + 1]) for i in range(4, len(argv), 2)]
    # The zstd magic occurs inside every .zst firmware file the early archive carries, so the
    # compressed archive is found by walking the early archive's headers, not by searching.
    at = early_end(base)
    while at < len(base) and base[at] == 0:
        at += 1
    if base[at:at + 4] != ZSTD:
        raise SystemExit("no zstd frame after the early archive in %s" % argv[1])
    whole = bytearray(base[:at])
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        tmp.write(base[at:])
        path = tmp.name
    try:
        whole += subprocess.run(["zstd", "-dc", path], check=True, capture_output=True).stdout
    finally:
        os.unlink(path)
    out, kept, replaced = bytearray(), 0, 0
    for other, start, end in entries(bytes(whole)):
        if other == "TRAILER!!!":
            continue
        if other == name or other in [n for _, n in extra]:
            replaced += 1
            continue
        out += whole[start:end]
        kept += 1
    out += entry(name, data, 0o100755)
    for more, guest_name in extra:
        out += entry(guest_name, more, 0o100755)
    out += entry("TRAILER!!!", b"", 0)
    out += b"\0" * (-len(out) % 512)
    sys.stdout.buffer.write(out)
    print("replace-init: %d entries kept, %d named %s dropped, reference added, %d bytes" % (
        kept, replaced, name, len(out)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
