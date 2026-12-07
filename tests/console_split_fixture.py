#!/usr/bin/env python3
"""Build a run directory whose panel series and session picture are known, for the split's tests.

Kept as a script rather than a string inside the test because it needs Pillow to draw frames and to
save the bitmap, and the interpreter that has Pillow is not always the one running pytest. It is not
named test_*, so pytest does not collect it.

The panel and the bitmap are deliberately related in three ways a boot can present them: the same
picture on both sides, a panel holding some other desktop, and a panel holding a black screen. The
fixture also writes several feed frames, because whether the panel moved is a measurement the split
reports, and a test with one frame cannot pin it.

usage: console_split_fixture.py --out RUN --panel {held,live,match,black,none}
                                --desktop {ok,refused,absent} [--frames N]
"""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 400, 300
DESKTOP_W, DESKTOP_H = 320, 200

DEVICES_OK = ("desktop %dx%d bits=32 planes=1\n" % (DESKTOP_W, DESKTOP_H)
              + "device[0] name=\\\\.\\DISPLAY1 devicestring=Radeon HD 4550 flags=0x15 "
                "attached-to-desktop primary\n"
                "  monitor name=\\\\.\\DISPLAY1\\Monitor0 devicestring=Generic PnP Monitor flags=0x1\n"
                "bitblt and bmp ok\n")
DEVICES_REFUSED = ("desktop %dx%d bits=8 planes=1\n" % (DESKTOP_W, DESKTOP_H)
                   + "device[0] name=\\\\.\\DISPLAY1 devicestring=Radeon HD 4550 flags=0x1 primary\n"
                     "bitblt failed gle=0x5\n")


def session_desktop():
    """What the witness would have grabbed: a teal field, a title band, a taskbar strip."""
    im = Image.new("RGB", (DESKTOP_W, DESKTOP_H), (85, 169, 169))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, DESKTOP_W, 24), fill=(0, 0, 162))
    d.rectangle((0, DESKTOP_H - 24, DESKTOP_W, DESKTOP_H), fill=(30, 90, 130))
    d.rectangle((18, 60, 150, 120), fill=(240, 240, 240))
    return im


def panel_frame(kind, base, index):
    if kind == "black":
        return Image.new("RGB", (W, H), (0, 0, 0))
    if kind == "match":
        return base.resize((W, H))
    im = Image.new("RGB", (W, H), (12, 12, 12))
    d = ImageDraw.Draw(im)
    for row in range(12):
        y = 20 + row * 22
        for x in range(20, W - 20, 10):
            d.rectangle((x, y, x + 3, y + 5), fill=(235, 235, 235))
    if kind == "live":
        # Something inside the sampled centre changes between frames. A change confined to the frame's
        # edge, as an earlier draft had, is cropped away by the same centre crop that defines the
        # verdict, and then a moving panel measures static, which is the wrong answer for the wrong
        # reason.
        d.rectangle((110 + index * 60, 190, 170 + index * 60, 230), fill=(255, 255, 255))
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--panel", default="held")
    ap.add_argument("--desktop", default="ok")
    ap.add_argument("--frames", type=int, default=3)
    a = ap.parse_args()
    ev = a.out / "evidence" / "WINDOWS"
    feed = a.out / "feed"
    ev.mkdir(parents=True, exist_ok=True)
    feed.mkdir(parents=True, exist_ok=True)

    base = session_desktop()
    if a.panel != "none":
        for i in range(a.frames):
            name = "feed-%06d.png" % i
            frame = panel_frame(a.panel, base, i)
            frame.save(feed / name)
            if i == a.frames - 1:
                frame.save(a.out / ("snapshot-%s.png" % name[:-4]))

    if a.desktop == "ok":
        (ev / "display-devices.txt").write_text(DEVICES_OK)
        base.save(ev / "desktop.bmp")
    elif a.desktop == "refused":
        (ev / "display-devices.txt").write_text(DEVICES_REFUSED)
    else:
        (ev / "capture.txt").write_text("capture-start n1\n"
                                        "witness-skipped no driver volume nonce=n1\n"
                                        "capture-end n1\n")
    print("built %s panel=%s desktop=%s frames=%d" % (a.out, a.panel, a.desktop, a.frames))


if __name__ == "__main__":
    main()
