#!/usr/bin/env python3
"""Name the console split from the two pictures a boot leaves: the panel's, and the session's.

Why the split decides anything. Three boots of this campaign graded the same display-path line and ended
the same way, and the two readings still standing differ in a fact invisible from outside the guest.
Under the console-assignment reading the vendor adapter owns the panel while the session composes its
desktop on the fallback slot. Under the bring-up reading the session never renders a desktop on the
vendor adapter at all. The feed photograph answers the first question only if the panel is in it, and the
in-guest bitmap answers the second only if the session was asked. This file puts those two answers side
by side, and refuses to name a reading when either side is missing, because a guess here costs a boot.

Each side is measured by the tool that already owns it: the panel by `glkvm-frame-crop.py`'s inset and
glyph count, which knows the appliance's page apart from the guest's video, and the session by
`load-verify.py`'s `desktop` claim, which compares the bitmap with the size the session itself recorded.
Nothing here re-derives either judgement, so a fix cannot land in one of them alone.

usage: console-split.py --run DIR [--frame PATH] [--record PATH]

exit: 0 a reading was named, 2 the run directory is wrong, 3 the split could not be named and the
      reason says which side owes what
"""
import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent


def image_module():
    """Pillow, or a refusal that names the interpreter to run this with.

    Imported lazily so `split()`, the table the whole tool turns on, can be tested on a machine that
    has no imaging library at all. A module that dies at import cannot be tested at all.
    """
    try:
        from PIL import Image
        return Image
    except ImportError:
        sys.exit("console-split: Pillow is needed to measure the two pictures; run it with "
                 "./venv/bin/python after `./venv/bin/pip install pillow`, or with the system python3 "
                 "if that one has it")


def rig_module(name, file):
    spec = importlib.util.spec_from_file_location(name, (RIG / file).as_posix())
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_of(path):
    """The whole digest: a record whose hash is shortened cannot be checked against anything."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def panel_side(frame):
    """What the panel carried, measured the way frames are already measured."""
    crop = rig_module("glkvm_frame_crop", "glkvm-frame-crop.py")
    Image = image_module()
    with Image.open(frame) as im:
        box, how = crop.video_box(im)
        video = im.crop(box)
        bright, rows = crop.text_stats(video)
    # `rows`, not `bright`, is the discriminator, and that is the existing instrument's own verdict:
    # the frame carries a one-sample-tall bright line at the picture's lower edge on every frame, so a
    # screen with nothing drawn still measures bright pixels. `text_stats` filters that by requiring a
    # run of two sampled rows, which is what a glyph row is at this scale.
    state = "content" if rows else "black"
    if how == "fallback":
        state = "no-inset"
    detail = ("inset %s %s, %dx%d, bright_px=%d, glyph_rows=%d"
              % (box, how, box[2] - box[0], box[3] - box[1], bright, rows))
    return {"source": frame.name, "state": state, "detail": detail, "bright_px": bright,
            "glyph_rows": rows, "inset": how, "sha256": sha256_of(frame)}


def guest_side(run, lv):
    """What the session composed, read by the claim that already grades the witness."""
    claim = lv.Claim("desktop", False)
    lv.grade_desktop(run, claim)
    return {"source": "WINDOWS/desktop.bmp", "state": claim.state, "marker": claim.marker,
            "detail": claim.detail}


def split(panel, guest):
    """The table the two readings turn on. Every row is a fact pair, and the unnamed case says which
    side owes the evidence rather than inventing a third reading."""
    if guest["marker"] == "no-drawable-surface":
        return ("session-not-rendering",
                "the session's own desktop DC refused the copy, so there was no desktop to put on any "
                "panel; the panel's state is beside the point")
    if panel["state"] == "content" and guest["state"] == "PASS":
        return ("panel-carries-the-session",
                "the panel carries content and the session's bitmap decodes at the size the session "
                "recorded, so the vendor adapter is drawing what the guest is showing")
    if panel["state"] == "black" and guest["state"] == "PASS":
        return ("console-elsewhere",
                "the session composed a desktop and the panel is black, so the console was assigned "
                "somewhere other than the adapter the session is showing")
    if panel["state"] == "content" and guest["state"] != "PASS":
        return ("unresolved",
                "the panel carries content while the session's picture is %s (%s), which the feed "
                "cannot distinguish from the console on another adapter" % (guest["state"],
                                                                            guest["marker"] or "no marker"))
    return ("unresolved",
            "the panel is %s and the session's picture is %s (%s): a black panel with no desktop to "
            "compare it against names neither reading" % (panel["state"], guest["state"],
                                                          guest["marker"] or "no marker"))


NEEDS = {
    "no-witness": "the Startup hook never ran the witness: re-stage with ./stage-install-channel.sh "
                  "and boot with ./run-experiment.sh, which is also where the hook digest is checked",
    "capture-lost": "the witness wrote its two files and the read-back took neither: check that "
                    "run-experiment.sh still lists WINDOWS/desktop.bmp and WINDOWS/display-devices.txt",
    "no-bitmap": "the hook was cut off between the two writes; read WINDOWS/capture.txt for the last "
                 "line it recorded",
    "no-decoder": "run the split with a python that has Pillow: ./venv/bin/pip install pillow",
    "no-size-line": "display-devices.txt is truncated: the copy out raced the write, so re-boot",
    "undecodable-bitmap": "the bitmap no decoder accepts: ./build-desktop-witness.sh rebuilds the "
                          "witness, and its layout is pinned by the asserts in bmp-write.h",
    "size-disagrees": "the bitmap and the session disagree about the size, so the header is wrong: "
                      "./build-desktop-witness.sh, and see the _Static_assert lines in bmp-write.h",
    "": "the desktop claim has no marker, which means grade_desktop changed shape without saying why",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--frame", type=Path, default=None,
                    help="the feed frame to read; the newest snapshot-*.png in the run by default")
    ap.add_argument("--record", type=Path, default=None,
                    help="where to write the JSON; the run's console-split.json by default")
    a = ap.parse_args()
    run = a.run
    if not run.is_dir():
        print("console-split: no such run directory: %s" % run, file=sys.stderr)
        print("  remedy: ./run-experiment.sh --golden <golden> --channel <channel> --name <name>, "
              "which creates it", file=sys.stderr)
        return 2

    frame = a.frame
    if frame is None:
        found = sorted(run.glob("snapshot-*.png"))
        if not found:
            print("console-split: no snapshot-*.png in %s, so the panel side is empty" % run,
                  file=sys.stderr)
            print("  remedy: boot with GLKVM_PASS set in the launcher's environment; run-experiment.sh "
                  "photographs the feed during the hold and records frames=unattempted when the "
                  "credential is absent", file=sys.stderr)
            return 3
        frame = found[-1]

    lv = rig_module("load_verify", "load-verify.py")
    panel = panel_side(frame)
    guest = guest_side(run, lv)
    reading, why = split(panel, guest)

    print("panel     %-22s %s" % (panel["state"], panel["detail"]))
    print("session   %-22s %s" % (guest["state"], guest["detail"]))
    print("split     %s" % reading)
    print("          %s" % why)

    record = a.record or (run / "console-split.json")
    record.write_text(json.dumps({"panel": panel, "session": guest, "reading": reading, "why": why},
                                 indent=2, sort_keys=True) + "\n")
    print("recorded  %s" % record)

    if reading == "unresolved":
        owe = NEEDS.get(guest["marker"], NEEDS[""])
        print("          the split cannot be named yet: %s" % owe, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
