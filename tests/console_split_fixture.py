#!/usr/bin/env python3
"""Build a run directory whose panel and session sides are known, for tests/test_console_split.py.

Kept as a script rather than a string inside the test because it needs Pillow to draw the frames and
to save the bitmap, and the interpreter that has Pillow is not always the one running pytest. It is not
named test_*, so pytest does not collect it.

usage: console_split_fixture.py --out RUN --panel {content,black,no-inset,none}
                                --desktop {ok,refused,absent}
"""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 400, 300
PAGE = (204, 204, 204)
# The inset dominates the page, as it does on the real appliance: `video_box` calls a column
# part of the video when two thirds of it is dark, so a page that is mostly chrome gives the
# classifier nothing to find.
INSET = (24, 44, 376, 284)
DESKTOP_W, DESKTOP_H = 320, 200

DEVICES_OK = ("desktop %dx%d bits=32 planes=1\n" % (DESKTOP_W, DESKTOP_H)
              + "device[0] name=\\\\.\\DISPLAY1 devicestring=Radeon HD 4550 flags=0x15 "
                "attached-to-desktop primary\n"
                "  monitor name=\\\\.\\DISPLAY1\\Monitor0 devicestring=Generic PnP Monitor flags=0x1\n"
                "bitblt and bmp ok\n")
DEVICES_REFUSED = ("desktop %dx%d bits=8 planes=1\n" % (DESKTOP_W, DESKTOP_H)
                   + "device[0] name=\\\\.\\DISPLAY1 devicestring=Radeon HD 4550 flags=0x1 primary\n"
                     "bitblt failed gle=0x5\n")


def panel(kind):
    im = Image.new("RGB", (W, H), PAGE)
    d = ImageDraw.Draw(im)
    if kind == "no-inset":
        return im
    d.rectangle(INSET, fill=(0, 0, 0))
    if kind == "content":
        # Drawn the way a screen with something on it is actually measured: rows of short bright runs
        # with dark between them. Solid bars were the first attempt and they defeat `video_box`, which
        # calls a row part of the video when most of it is dark, so a fixture of solid white lines is a
        # page with no video in it rather than a screen with content on it.
        for row in range(10):
            y = INSET[1] + 20 + row * 22
            for x in range(INSET[0] + 10, INSET[2] - 12, 10):
                d.rectangle((x, y, x + 2, y + 4), fill=(240, 240, 240))
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--panel", default="content")
    ap.add_argument("--desktop", default="ok")
    a = ap.parse_args()
    ev = a.out / "evidence" / "WINDOWS"
    ev.mkdir(parents=True, exist_ok=True)

    if a.panel != "none":
        panel(a.panel).save(a.out / "snapshot-000001.png")

    if a.desktop == "ok":
        (ev / "display-devices.txt").write_text(DEVICES_OK)
        bmp = Image.new("RGB", (DESKTOP_W, DESKTOP_H), (0, 0, 0))
        ImageDraw.Draw(bmp).rectangle((10, 10, 100, 40), fill=(255, 255, 255))
        bmp.save(ev / "desktop.bmp")
    elif a.desktop == "refused":
        (ev / "display-devices.txt").write_text(DEVICES_REFUSED)
    else:
        (ev / "capture.txt").write_text("capture-start n1\n"
                                        "witness-skipped no driver volume nonce=n1\n"
                                        "capture-end n1\n")
    print("built %s panel=%s desktop=%s" % (a.out, a.panel, a.desktop))


if __name__ == "__main__":
    main()
