#!/usr/bin/env python3
"""Measure and crop the console inside a GLKVM frame, so a frame can be read and counted (plan/0011).

A frame is a screenshot of the appliance's web page: a toolbar, the guest's video inset, and a
status bar. The console text is tiny glyphs on black inside that inset, so a naive measure of
brightness counts the page's own light-grey chrome, and tesseract reads the status bar. This finds
the video by looking for the dark rectangle, then reports what is on it: bright pixels and rows of
glyphs. A screen the card drew on has rows; a screen it drew nothing on has none.

It also writes the crop of the text, enlarged, because the saved PNG at full size is not legible to
a viewer, and a witness nobody can read is not a witness.

Usage: glkvm-frame-crop.py <FRAMES_DIR> [--out DIR] [--scale N] [--no-ocr]
"""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow is needed to measure frames; install it or read the PNGs whole")

DARK = 60      # at or below this, a pixel is the black of a console
LIGHT = 90     # above this, a pixel is something drawn


def video_box(im, step=4, min_dark_frac=0.6):
    """The largest dark rectangle: the guest's video, not the appliance's page.

    Columns and rows are sampled, and a column belongs to the video when most of its pixels are the
    black of a console. The longest such run, in each direction, is the inset. A page of chrome is
    light, so it is excluded by the same test that includes the video.
    """
    gray = im.convert("L")
    w, h = gray.size
    px = gray.load()
    step = 4
    ys = list(range(0, h, step))
    dark_frac_cols = [sum(1 for y in ys if px[x, y] <= DARK) / len(ys) for x in range(0, w, step)]

    def longest_run(fracs):
        best = (0, 0)
        start = None
        for i, f in enumerate(fracs):
            if f >= min_dark_frac:
                if start is None:
                    start = i
            elif start is not None:
                if i - start > best[1] - best[0]:
                    best = (start, i)
                start = None
        if start is not None and len(fracs) - start > best[1] - best[0]:
            best = (start, len(fracs))
        return best

    # The columns first, then the rows measured only across those columns: a narrow guest mode
    # leaves most of the page's width light, so a row through the video is not mostly dark when it
    # is judged against the whole frame.
    cx = longest_run(dark_frac_cols)
    x0, x1 = cx[0] * step, min(w, cx[1] * step)
    xs = list(range(x0, max(x0 + step, x1), step))
    dark_frac_rows = [sum(1 for x in xs if px[x, y] <= DARK) / len(xs) for y in range(0, h, step)]
    cy = longest_run(dark_frac_rows)
    y0, y1 = cy[0] * step, min(h, cy[1] * step)
    if x1 - x0 < w * 0.3 or y1 - y0 < h * 0.3:
        # No dark rectangle worth the name: fall back to the middle band and say so, so a reader
        # knows this frame was measured against a guess rather than a found inset.
        return (int(w * 0.1), int(h * 0.15), int(w * 0.9), int(h * 0.85)), "fallback"
    return (x0, y0, x1, y1), "found"


def text_stats(video, min_px=8, min_run=2):
    """Bright pixels and rows of glyphs on the video, counted on a sampled grid.

    A row of glyphs is a run of sampled rows that carry bright pixels. The frame also carries a
    one-sample-tall bright line at the bottom edge of the picture, on every frame, wedged or not, so
    a run has to be at least `min_run` samples tall to count: a glyph row is two samples or more at
    this scale and an edge line is one. Without that filter a frame with nothing drawn looks like it
    has something on it, which is exactly the false witness worth avoiding.
    """
    gray = video.convert("L")
    px = gray.load()
    w, h = gray.size
    step = 2
    bright = 0
    widths = []
    for y in range(0, h, step):
        row = 0
        for x in range(0, w, step):
            if px[x, y] > LIGHT:
                row += 1
        bright += row
        widths.append(row)
    runs = 0
    inside = 0
    for n in widths:
        if n >= min_px:
            inside += 1
        else:
            if inside >= min_run:
                runs += 1
            inside = 0
    if inside >= min_run:
        runs += 1
    return bright, runs


def text_box(video, cutoff=LIGHT):
    gray = video.convert("L").point(lambda p: 255 if p > cutoff else 0)
    return gray.getbbox()


def ocr(path):
    try:
        out = subprocess.run(["tesseract", str(path), "stdout", "--psm", "6"],
                             capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("frames")
    ap.add_argument("--out", default="")
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--no-ocr", action="store_true")
    a = ap.parse_args()

    src = Path(a.frames).resolve()
    dest = (Path(a.out) if a.out else src / "crops").resolve()
    dest.mkdir(parents=True, exist_ok=True)

    records = []
    for f in sorted(src.glob("*.png")):
        if dest in f.parents:
            continue
        im = Image.open(f)
        box, how = video_box(im)
        video = im.crop(box)
        bright, rows = text_stats(video)
        crop_path = None
        inner = text_box(video) if rows else None
        if inner or rows == 0:
            # With glyphs, crop to them and enlarge. With none, crop the whole picture, so a reader
            # of the wedge frames sees the empty screen itself rather than a strip of its edge.
            if inner:
                pad = 6
                x0, y0, x1, y1 = inner
                inner = (max(0, x0 - pad), max(0, y0 - pad),
                         min(video.width, x1 + pad), min(video.height, y1 + pad))
            crop = video.crop(inner) if inner else video
            crop = crop.resize((crop.width * a.scale, crop.height * a.scale), Image.LANCZOS)
            crop_path = dest / (f.stem + "-crop.png")
            crop.save(crop_path)
        line = "" if a.no_ocr or crop_path is None else ocr(crop_path)
        if line:
            (dest / (f.stem + "-crop.txt")).write_text(line + "\n")
        records.append({
            "frame": f.name, "video_box": list(box), "video": how,
            "video_w": box[2] - box[0], "video_h": box[3] - box[1],
            "bright_px": bright, "text_rows": rows,
            "console": "black" if rows == 0 else "%d text row(s)" % rows,
            "crop": crop_path.name if crop_path else None,
            "crop_sha256": hashlib.sha256(crop_path.read_bytes()).hexdigest()[:16] if crop_path else None,
            "ocr_sha256": hashlib.sha256(line.encode()).hexdigest()[:16] if line else None,
        })
        print("%-24s video=%-8s %-9s bright=%-7d rows=%-2d  %s"
              % (f.name, how, "%dx%d" % (box[2] - box[0], box[3] - box[1]), bright, rows,
                 line.splitlines()[0][:44] if line else ""))

    (dest / "crop-measures.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in records))
    blank = sum(1 for r in records if r["console"] == "black")
    print("-- %d frame(s) measured, %d with nothing drawn, %d with glyphs, crops in %s"
          % (len(records), blank, len(records) - blank, dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
