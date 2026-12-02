#!/usr/bin/env python3
"""Compare the guest's CP instruction RAM dump with the firmware file the driver loaded.

The reference guest dumps the ME's and PFP's instruction RAM through the static pci-mmio
helper into its report (`=== meram ===`, `=== pfp ===`, one "name I 0xVALUE" line per
dword). The driver loaded that ucode from a firmware file whose header carries
ucode_size_bytes at +20 and ucode_array_offset_bytes at +24 (amdgpu_ucode.h), and wrote it
through CP_ME_RAM_WADDR / CP_PFP_UCODE_ADDR starting at index 0. This script decompresses
the file and compares it with the card's RAM dword by dword: a match means the upload
reached the card intact and the wedge holds the engine some other way (RLC, clocks, power
state); a mismatch names the first dword that differs, which puts the lead on the write
path (plan/0011).

Usage: compare-hawaii-me.py <report.txt> [--me <firmware>] [--pfp <firmware>]

Exit: 0 every compared dword matches, 1 a dword differs, 2 the input is unusable.
"""
import argparse
import re
import struct
import subprocess
import sys

LINE = re.compile(r"^([A-Za-z0-9_-]+) (\d+) 0x([0-9a-fA-F]{8})$")


def section(lines, name):
    """One === name === section's dump lines, as an index-ordered dword list."""
    try:
        start = lines.index("=== %s ===" % name)
    except ValueError:
        return None
    words = {}
    for line in lines[start + 1:]:
        if line.startswith("==="):
            break
        m = LINE.match(line)
        if m and m.group(1) == name:
            words[int(m.group(2))] = int(m.group(3), 16)
    return [words[i] for i in sorted(words)]


def firmware(path):
    """(version, ucode dwords) of a firmware file: header size at +20, array at +24."""
    if str(path).endswith(".zst"):
        raw = subprocess.run(["zstd", "-dc", str(path)], check=True,
                             stdout=subprocess.PIPE).stdout
    else:
        raw = open(path, "rb").read()
    if len(raw) < 28:
        raise ValueError("%s: %d bytes is shorter than a header" % (path, len(raw)))
    size, = struct.unpack_from("<I", raw, 20)
    offset, = struct.unpack_from("<I", raw, 24)
    version, = struct.unpack_from("<I", raw, 16)
    if not size or offset + size > len(raw):
        raise ValueError("%s: ucode 0x%x bytes at +0x%x does not fit in %d bytes"
                         % (path, size, offset, len(raw)))
    return version, struct.unpack_from("<%dI" % (size // 4), raw, offset)


def compare(name, dump, path):
    version, words = firmware(path)
    n = min(len(dump), len(words))
    diff = next((i for i in range(n) if dump[i] != words[i]), None)
    print("%s: file version 0x%x, %d ucode dwords; the report holds %d, compared %d"
          % (name, version, len(words), len(dump), n))
    if diff is None:
        if len(dump) < len(words):
            print("MATCH %s: the first %d of the file's %d ucode dwords are in the card's"
                  " RAM as loaded" % (name, len(dump), len(words)))
        else:
            print("MATCH %s: all %d ucode dwords are in the card's RAM as loaded"
                  % (name, len(words)))
        return True
    if diff == 0:
        print("MISMATCH %s: differs at dword 0: file 0x%08x, card 0x%08x"
              % (name, words[0], dump[0]))
    else:
        print("MISMATCH %s: the first %d dwords agree, differs at %d: file 0x%08x, card 0x%08x"
              % (name, diff, diff, words[diff], dump[diff]))
    return False


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--me", default="/usr/lib/firmware/amdgpu/hawaii_me.bin.zst")
    ap.add_argument("--pfp", default="/usr/lib/firmware/amdgpu/hawaii_pfp.bin.zst")
    ap.add_argument("--ce", default="/usr/lib/firmware/amdgpu/hawaii_ce.bin.zst")
    args = ap.parse_args(argv)
    try:
        lines = open(args.report, errors="replace").read().splitlines()
    except OSError as e:
        print("FAIL cannot read %s: %s" % (args.report, e))
        return 2
    verdicts = []
    for name, path in (("meram", args.me), ("pfp", args.pfp), ("ce", args.ce),
                       ("meram-pre", args.me), ("pfp-pre", args.pfp), ("ce-pre", args.ce),
                       ("meram-ro", args.me), ("pfp-ro", args.pfp),
                       ("meram-postro", args.me), ("pfp-postro", args.pfp),
                       ("meram-halt", args.me), ("pfp-halt", args.pfp), ("ce-halt", args.ce),
                       ("meram-unhalt", args.me), ("pfp-unhalt", args.pfp),
                       ("ce-unhalt", args.ce)):
        dump = section(lines, name)
        if dump is None:
            continue
        if not dump:
            print("FAIL %s: the === %s === section is empty" % (args.report, name))
            return 2
        try:
            verdicts.append(compare(name, dump, path))
        except (OSError, ValueError, struct.error, subprocess.CalledProcessError) as e:
            print("FAIL %s: %s" % (name, e))
            return 2
    if not verdicts:
        print("FAIL %s carries no meram or pfp dump" % args.report)
        return 2
    if not all(verdicts):
        return 1
    print("ok: the instruction RAM the card holds equals the ucode the driver loaded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
