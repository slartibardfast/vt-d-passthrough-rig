#!/usr/bin/env python3
"""desktop_picture.py - is the desktop a boot left readable? (plan/0012#the-display-verdict-on-the-superset)

`desktop-drawer.py` says which driver draws. This reads the picture, `desktop.bmp`, the guest's own copy of
its screen, for the damage a memory-layout fault leaves: the card stores a surface in 8x8 pixel blocks, so a
wrong layout puts whole blocks in the wrong places and shows memory nobody wrote.

  noise      the share of 8x8 blocks that vary strongly in every colour channel
  seams      brightness steps across block borders, against steps inside blocks; near 1 in a real picture

It does not recognise a desktop. A readable picture still has to be looked at once.

Usage: desktop_picture.py <desktop.bmp> [--json]
Exit:  0 readable, 1 scrambled or blank, 2 an input error.
"""
import argparse
import json
import struct
import sys

NOISE_STD, NOISE_MAX, SEAMS_MAX = 45, 0.01, 1.35
SAMPLE = 3                                   # every third block row and column: 2560x1440 in about a second


def read(path):
    """(width, height, function from (x, y) to a pixel's offset, the bytes)"""
    b = open(path, "rb").read()
    if b[:2] != b"BM":
        raise ValueError("not a bitmap")
    off, = struct.unpack_from("<I", b, 10)
    w, h, _planes, bpp = struct.unpack_from("<iiHH", b, 18)
    if bpp not in (24, 32):
        raise ValueError("%d bits per pixel, want 24 or 32" % bpp)
    size, rows = bpp // 8, abs(h)
    stride = (w * size + 3) // 4 * 4
    if len(b) < off + stride * rows:
        raise ValueError("the bitmap is cut short")
    return w, rows, lambda x, y: off + (rows - 1 - y if h > 0 else y) * stride + x * size, b, size


def spread(values):
    mean = sum(values) / len(values)
    return (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5


def judge(picture):
    w, h, at, b, size = picture
    blocks = noisy = inside = border = 0
    lo, hi = 255, 0
    for by in range(0, h // 8, SAMPLE):
        for bx in range(0, w // 8 - 1, SAMPLE):
            rows = [b[at(bx * 8, by * 8 + r):at(bx * 8, by * 8 + r) + 9 * size] for r in range(8)]
            channels = [[v for row in rows for v in row[c:8 * size:size]] for c in range(3)]
            blocks += 1
            noisy += min(max(c) - min(c) for c in channels) > NOISE_STD \
                and min(spread(c) for c in channels) > NOISE_STD
            lo, hi = min(lo, *map(min, channels)), max(hi, *map(max, channels))
            for row in rows:
                step = [abs(row[k + size] - row[k]) for k in range(1, 8 * size, size)]     # the green channel
                border += step[7]
                inside += sum(step[:7]) / 7
    noise, seams = noisy / blocks, border / max(inside, 0.05 * blocks * 8)
    blank = hi - lo < 8
    return {"noise": round(noise, 4), "seams": round(seams, 2), "blank": blank,
            "readable": not blank and noise <= NOISE_MAX and seams <= SEAMS_MAX}


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("picture")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv[1:])
    try:
        d = judge(read(a.picture))
    except (OSError, ValueError, struct.error) as e:
        print("input error: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(d) if a.json else "picture: %s (noise %.1f%%, seams %.2f)" % (
        "READABLE" if d["readable"] else "BLANK" if d["blank"] else "SCRAMBLED", 100 * d["noise"], d["seams"]))
    return 0 if d["readable"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
