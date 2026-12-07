#!/usr/bin/env python3
"""The feed classifier, in one file: what a picture is, and whether two of them are the same picture.

Two jobs, both already performed somewhere else in the rig and neither written down where a second
caller could use it. `signal-state.sh` carried the variety rule inside a bash heredoc, and
`console-split.py` needs the same rule for the panel and for the guest's own bitmap, so the rule lives
here and both callers ask.

`classify` answers what a single picture shows. `compare` answers whether two pictures are the same
picture, which is the question a console split turns on: a panel can carry a desktop and still not be
carrying *this session's* desktop. The measure is a mean absolute difference of a small grayscale
thumbnail, because the feed is H.264 and a frozen source still differs pixel from pixel between frames.
The numbers this campaign measured, which are what the thresholds are set against: a panel against
itself eight minutes later, 0.13; two different Windows desktops, 21; a session's own bitmap against the
panel image that was not it, 132.

usage: signal_state.py --file FRAME [--out FILE]
       signal_state.py --series GLOB
"""
import argparse
import glob
import sys
from collections import Counter
from pathlib import Path

def pil():
    """Pillow, or a refusal that names the interpreter to run this with.

    Imported on demand so the thresholds and the table around them can be read and tested on a machine
    with no imaging library. A module that exits at import cannot be imported by a test of its logic.
    """
    try:
        from PIL import Image, ImageChops
        return Image, ImageChops
    except ImportError:
        sys.exit("signal_state: Pillow is needed; install it with ./venv/bin/pip install pillow or run "
                 "this with the system python3 if that one has it")

THUMB = (48, 27)
SAME = 8.0        # below this the two pictures are the same picture
DIFFERENT = 20.0  # above this they are not; between the two the answer is refused


def centre(path):
    """The picture inside a frame, not the page around it.

    Both a browser page and a video-element crop have chrome: the appliance's toolbar and its stats
    overlay. Sampling the middle keeps the guest's picture and drops both, and it is the region
    `signal-state.sh` has always sampled, so a verdict from here matches a verdict read off the shell.
    """
    Image, _ = pil()
    im = Image.open(path).convert("RGB")
    w, h = im.size
    return im.crop((int(w * 0.20), int(h * 0.10), int(w * 0.80), int(h * 0.90)))


def classify(path):
    """What one picture shows: no-signal, signal-black, uniform-(c), low-variety-N, signal-content."""
    crop = centre(path)
    px = crop.load()
    w, h = crop.size
    c = Counter(px[x, y] for x in range(0, w, 5) for y in range(0, h, 5))
    if not c:
        return "no-capture", "the crop was empty: %s is smaller than the sampling grid" % Path(path).name
    top, count = c.most_common(1)[0]
    variety = len(c)
    total = sum(c.values())
    detail = "sampled=%d colors=%d dominant=%s %.0f%%" % (total, variety, top, 100.0 * count / total)
    if variety <= 2 and top == (0, 0, 0):
        return "signal-black", detail
    if variety <= 2:
        return "uniform-%s" % (top,), detail
    if variety > 50:
        return "signal-content", detail
    return "low-variety-%d" % variety, detail


def thumb(path):
    return centre(path).convert("L").resize(THUMB)


def compare(one, two):
    """How far apart two pictures are, on a 0..255 scale."""
    _, ImageChops = pil()
    d = ImageChops.difference(thumb(one), thumb(two))
    hist = d.histogram()
    return sum(i * n for i, n in enumerate(hist)) / float(THUMB[0] * THUMB[1])


def verdict(distance):
    if distance < SAME:
        return "same-picture"
    if distance > DIFFERENT:
        return "different-pictures"
    return "unsure"


def series(paths):
    """Whether a run of frames is the same picture throughout, which is what separates a live panel
    from one holding an old frame. Reported with its number rather than as a bare verdict, because a
    desktop whose only motion is a tray clock is a genuine edge case and a reader should see the size
    of the change."""
    paths = [Path(p) for p in paths]
    if len(paths) < 2:
        return {"frames": len(paths), "mad": None, "state": "single-frame"}
    _, ImageChops = pil()
    first, last = thumb(paths[0]), thumb(paths[-1])
    d = ImageChops.difference(first, last)
    mad = sum(i * n for i, n in enumerate(d.histogram())) / float(THUMB[0] * THUMB[1])
    return {"frames": len(paths), "mad": round(mad, 3),
            "state": "static" if mad < SAME else "changing"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", type=Path, help="classify one picture")
    ap.add_argument("--series", help="glob of frames, to ask whether the panel is holding a picture")
    ap.add_argument("--out", type=Path, help="write the verdict line here as well as printing it")
    a = ap.parse_args()
    if not a.file and not a.series:
        print("signal_state: give --file or --series", file=sys.stderr)
        return 2
    lines = []
    if a.file:
        verdict, detail = classify(a.file)
        lines.append("%s %s" % (verdict, detail))
    if a.series:
        got = series(sorted(glob.glob(a.series)))
        lines.append("series frames=%d mad=%s %s" % (got["frames"],
                                                     "n/a" if got["mad"] is None else "%.2f" % got["mad"],
                                                     got["state"]))
    for line in lines:
        print(line)
    if a.out:
        a.out.write_text("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
