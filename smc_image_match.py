#!/usr/bin/env python3
"""smc_image_match.py - does the card's SMC SRAM hold the ucode? (call/0066)

`hawaii_cfg_reset.py smc-sram --smc-raw` stores each SRAM word as the register read returned it,
little-endian. The ucode file is a big-endian byte stream: the SMC is a big-endian core, and the
driver's uploader (like amdgpu's) assembles each word from four bytes, first byte highest. A
byte-for-byte comparison of the two files therefore differs from offset 0x15 on every correct load,
which is the reading call/0053 took for a race with the firmware's own boot. This compares words.

A running firmware and the driver both write the tables after the code, so a read taken after the
start differs there and nowhere else. CODE_END is the lowest offset that any post-run read of a
Hawaii-loaded boot in this rig's record differs at. The match needs every word below it equal and
at least MIN_EQUAL of the whole image; a read taken before the start is equal throughout.

Usage: smc_image_match.py <sram.bin> [--ucode hawaii_smc.bin]
       Exit 0 the image is there, 1 it is not, 2 an input error.
"""
import argparse
import json
import os
import struct
import sys

LOAD_BYTES = 0x1FDEC
CODE_END = 0x18B24
MIN_EQUAL = 0.95
DEFAULT_UCODE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "work", "linux-reference", "hawaii_smc.bin")


def match(sram, payload):
    """Compare an SRAM read (little-endian words) with a ucode payload (big-endian stream)."""
    n = len(payload) // 4
    if len(sram) < n * 4:
        return {"match": False, "reason": "the read is %d bytes, shorter than the image's %d"
                % (len(sram), n * 4)}
    got = struct.unpack("<%dI" % n, sram[:n * 4])
    want = struct.unpack(">%dI" % n, payload[:n * 4])
    diff = [i * 4 for i in range(n) if got[i] != want[i]]
    below = [o for o in diff if o < CODE_END]
    equal = n - len(diff)
    r = {"words": n, "equal": equal, "first_difference": hex(diff[0]) if diff else None,
         "code_words_different": len(below), "exact": not diff,
         "match": not below and equal >= MIN_EQUAL * n}
    if not r["match"]:
        r["reason"] = "%d of %d words differ, %d of them in the code below %#x" % (
            len(diff), n, len(below), CODE_END)
    return r


def payload_of(path):
    blob = open(path, "rb").read()
    size, offset = struct.unpack_from("<II", blob, 20)
    if size != LOAD_BYTES or offset + size > len(blob):
        raise ValueError("%s does not name a %#x-byte Hawaii ucode" % (path, LOAD_BYTES))
    return blob[offset:offset + size]


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("sram")
    ap.add_argument("--ucode", default=DEFAULT_UCODE)
    a = ap.parse_args(argv[1:])
    try:
        r = match(open(a.sram, "rb").read(), payload_of(a.ucode))
    except (OSError, ValueError, struct.error) as e:
        print("input error: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(r, sort_keys=True))
    return 0 if r["match"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
