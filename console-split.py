#!/usr/bin/env python3
"""Name the console split from the two pictures a boot leaves: the panel's, and the session's.

Why the split decides anything. Three boots of this campaign graded the same display-path line and ended
the same way, and the two readings still standing differ in a fact invisible from outside the guest.
Under the console-assignment reading the vendor adapter owns the panel while the session composes its
desktop on the fallback slot. Under the bring-up reading the session never renders a desktop on the
vendor adapter at all.

What the first version got wrong, and why the shape matters. Reading the panel as "does it carry a
picture" and the session as "did it compose one" is not enough: on 2026-12-07 the panel carried a
Windows desktop and the session had composed a Windows desktop, and the two had nothing to do with each
other. The panel's picture was a held frame from an earlier boot, at a mode the session was never in.
The only question that separates the readings is whether the panel is carrying *this session's* desktop,
so that is the measurement the tool makes: the session's own bitmap against the feed frame, both
reduced the same way. A panel-versus-itself number rides along, because a picture that has not changed
in eight minutes is worth saying out loud even when it is not the criterion.

Each side is measured by the tool that owns it: `signal_state.py` for both pictures, which is also what
`signal-state.sh` calls, and `load-verify.py`'s `desktop` claim for whether the session's picture is
sound. Nothing here re-derives those judgements, so a fix cannot land in one of them alone.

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


def rig_module(name, file):
    spec = importlib.util.spec_from_file_location(name, (RIG / file).as_posix())
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_of(path):
    """The whole digest: a record whose hash is shortened cannot be checked against anything."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def panel_side(frame, ss):
    """What the card's output carried, and whether it was a picture that moved."""
    verdict, detail = ss.classify(frame)
    run = frame.parent.parent if frame.parent.name == "feed" else frame.parent
    series = ss.series(sorted((run / "feed").glob("feed-*.png")) if (run / "feed").is_dir() else [frame])
    return {"source": frame.name, "state": verdict, "detail": detail, "series": series,
            "sha256": sha256_of(frame)}


def guest_side(run, lv):
    """What the session composed, read by the claim that already grades the witness."""
    claim = lv.Claim("desktop", False)
    lv.grade_desktop(run, claim)
    return {"source": "WINDOWS/desktop.bmp", "state": claim.state, "marker": claim.marker,
            "detail": claim.detail}


def content_side(run, frame, ss):
    """Whether the panel is carrying the session's desktop, which is the question the split turns on."""
    bitmap = run / "evidence" / "WINDOWS" / "desktop.bmp"
    if not bitmap.is_file():
        return {"state": "no-bitmap", "mad": None}
    try:
        distance = ss.compare(frame, bitmap)
    except SystemExit:
        raise
    except Exception as exc:
        return {"state": "unreadable", "mad": None, "error": "%s: %s" % (type(exc).__name__, exc)}
    return {"state": ss.verdict(distance), "mad": round(distance, 2)}


def split(panel, guest, content):
    """The table the two readings turn on. Every row is a fact pair, and the unnamed case says which
    side owes the evidence rather than inventing a third reading."""
    # What the series can honestly say: it measures a 48x27 mean of the centre, so a desktop whose only
    # motion is a tray clock reads unchanged. The reading does not rest on this line, and the line does
    # not claim more than the measurement.
    held = "the panel measured unchanged across %d frame(s) at 48x27 (a clock tick would not show)" \
        % panel["series"]["frames"] if panel["series"]["state"] == "static" else \
        ("the panel measured changed across %d frame(s)" % panel["series"]["frames"]
         if panel["series"]["state"] == "changing" else "the panel has one frame, so change is unknown")
    if guest["marker"] == "no-drawable-surface":
        return ("session-not-rendering",
                "the session's own desktop DC refused the copy, so there was no desktop to put on any "
                "panel; the panel's state is beside the point")
    if content["state"] == "no-bitmap":
        return ("unresolved",
                "the panel has a picture and the session has none to compare it with, so nothing can "
                "say whether the panel is carrying it")
    if content["state"] in ("unreadable", "no-decoder"):
        return ("unresolved", "the session's bitmap could not be read (%s), and a comparison nobody "
                              "made names neither reading" % content.get("error", "no decoder"))
    if content["state"] == "same-picture":
        return ("panel-carries-the-session",
                "the panel and the session's own bitmap are the same picture (mean difference %s of "
                "255), so the vendor adapter is drawing what the guest is showing; %s"
                % (content["mad"], held))
    if content["state"] == "different-pictures":
        return ("console-elsewhere",
                "the panel and the session's bitmap are different pictures (mean difference %s of "
                "255) while the session composed a desktop the grader accepts, so the console was "
                "assigned somewhere other than the adapter driving the panel; %s"
                % (content["mad"], held))
    return ("unresolved",
            "the panel and the bitmap sit between the thresholds at mean difference %s of 255, and a "
            "reading bought by rounding is not worth a boot; %s" % (content.get("mad"), held))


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
    ss = rig_module("signal_state", "signal_state.py")
    panel = panel_side(frame, ss)
    guest = guest_side(run, lv)
    content = content_side(run, frame, ss)
    reading, why = split(panel, guest, content)

    print("panel     %-22s %s" % (panel["state"], panel["detail"]))
    print("panel     %-22s %s" % (panel["series"]["state"],
                                  "frames=%s mad=%s" % (panel["series"]["frames"],
                                                        panel["series"]["mad"])))
    print("session   %-22s %s" % (guest["state"], guest["detail"]))
    print("compare   %-22s mean difference %s of 255" % (content["state"], content.get("mad")))
    print("split     %s" % reading)
    print("          %s" % why)

    record = a.record or (run / "console-split.json")
    record.write_text(json.dumps({"panel": panel, "session": guest, "content": content,
                                  "reading": reading, "why": why}, indent=2, sort_keys=True) + "\n")
    print("recorded  %s" % record)

    if reading == "unresolved":
        print("          the split cannot be named yet: %s" % NEEDS.get(guest["marker"], NEEDS[""]),
              file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
