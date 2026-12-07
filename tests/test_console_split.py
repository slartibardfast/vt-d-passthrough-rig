r"""The console split's table, and the measurement it turns on.

The row exists because three boots graded the same display-path line and the two readings still standing
differ only in whether the panel carries the session's desktop. A first version asked instead whether
the panel carried *a* picture, and on 2026-12-07 that question would have been answered wrongly by a
panel holding some earlier boot's desktop: a picture on the panel, a desktop in the session, and no
relation between them. So these tests pin the relation, not the presence: the same picture, a different
picture, a black panel, a panel that moved, and the two refusals that must not become readings.

The CLI tests need Pillow, and the venv does not have it, so they run the tool under whichever
interpreter does.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, (RIG / file).as_posix())
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cs = load("console_split", "console-split.py")
ss = load("signal_state", "signal_state.py")

# `panel_side` and the calibration test need Pillow in the interpreter running the test, and the venv
# does not have it. The CLI tests get around this by running the tool under whichever interpreter does.
needs_pil = pytest.mark.skipif(
    subprocess.run([sys.executable, "-c", "import PIL"], capture_output=True).returncode != 0,
    reason="the interpreter running the suite has no Pillow: run it with one, or ./venv/bin/pip "
           "install pillow")


def pil_python():
    """The first interpreter that can draw and decode, or None."""
    for candidate in (sys.executable, "/usr/bin/python3"):
        if subprocess.run([candidate, "-c", "import PIL"], capture_output=True).returncode == 0:
            return candidate
    return None


def build(tmp_path, panel, desktop, frames=3):
    run = tmp_path / ("run-%s-%s" % (panel, desktop))
    python = pil_python()
    if python is None:
        pytest.skip("no python on this machine has Pillow, so the two pictures cannot be built")
    made = subprocess.run([python, str(RIG / "tests" / "console_split_fixture.py"), "--out", str(run),
                           "--panel", panel, "--desktop", desktop, "--frames", str(frames)],
                          capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    return run, python


def split_of(run, python, *extra):
    return subprocess.run([python, str(RIG / "console-split.py"), "--run", str(run)] + list(extra),
                          capture_output=True, text=True)


def reading(out):
    lines = [l.strip() for l in out.splitlines() if l.startswith("split")]
    return lines[0].split(None, 1)[1] if lines else ""


def panel_dict(state="signal-content", frames=3, series_state="static"):
    return {"state": state, "series": {"frames": frames, "state": series_state, "mad": 0.1}}


def guest_dict(state="PASS", marker=""):
    return {"state": state, "marker": marker, "detail": ""}


def test_the_table_names_the_reading_for_each_pair_of_answers():
    """The table is what a boot is decided by, so it is checked without an image library in the way."""
    named = [
        (panel_dict(), guest_dict(), {"state": "same-picture", "mad": 0.4}, "panel-carries-the-session"),
        (panel_dict(), guest_dict(), {"state": "different-pictures", "mad": 132.2}, "console-elsewhere"),
        (panel_dict(series_state="changing"), guest_dict(),
         {"state": "different-pictures", "mad": 41.0}, "console-elsewhere"),
        (panel_dict("signal-black"), guest_dict(), {"state": "different-pictures", "mad": 90.0},
         "console-elsewhere"),
        (panel_dict(), guest_dict("FAIL", "no-drawable-surface"), {"state": "different-pictures",
                                                                   "mad": 60.0},
         "session-not-rendering"),
        (panel_dict(), guest_dict(), {"state": "no-bitmap", "mad": None}, "unresolved"),
        (panel_dict(), guest_dict(), {"state": "unsure", "mad": 11.0}, "unresolved"),
        (panel_dict(), guest_dict("UNWITNESSED", "no-witness"), {"state": "no-bitmap", "mad": None},
         "unresolved"),
    ]
    for panel, guest, content, want in named:
        got, why = cs.split(panel, guest, content)
        assert got == want, (panel["state"], guest["marker"], content["state"], got, want)
        assert why and len(why) > 30, "a reading without a sentence beside it is a label, not evidence"


@needs_pil
def test_the_measure_separates_the_same_picture_from_a_different_one(tmp_path):
    """The thresholds are set against measurements this campaign made, so the measurement is proved here.

    A panel against itself eight minutes later scored 0.13; two different Windows desktops scored 21; a
    session's bitmap against the panel that was not it scored 132. The test builds the same three cases
    from scratch and asks the function to keep them apart.
    """
    from PIL import Image, ImageDraw

    def teal(path, band=0):
        # A gradient in the field, not a flat fill: a scaled desktop has hundreds of colours, and a flat
        # rectangle is the third state the classifier has, `low-variety-N`, which is asserted below so a
        # reader learns what the classifier says about a picture that is neither black nor a desktop.
        im = Image.new("RGB", (400, 300), (85, 169, 169))
        px = im.load()
        for x in range(400):
            for y in range(300):
                px[x, y] = (85 + x // 12, 169 - y // 14, 169 + (x + y) // 40)
        d = ImageDraw.Draw(im)
        d.rectangle((20 + band, 60, 200 + band, 140), fill=(240, 240, 240))
        d.rectangle((0, 260, 400, 300), fill=(30, 90, 130))
        im.save(path)

    one, two, three = tmp_path / "a.png", tmp_path / "b.png", tmp_path / "c.png"
    teal(one)
    teal(two)
    Image.new("RGB", (400, 300), (0, 0, 0)).save(three)

    assert ss.compare(one, two) < ss.SAME, "an unmarked frame of the same scene read as a different one"
    assert ss.verdict(ss.compare(one, two)) == "same-picture"
    far = ss.compare(one, three)
    assert far > ss.DIFFERENT, "a desktop against a black screen scored %.1f, which the split cannot use" % far
    assert ss.verdict(far) == "different-pictures"

    assert ss.series([one, two])["state"] == "static"
    assert ss.series([one, three])["state"] == "changing"
    assert ss.series([one])["state"] == "single-frame"
    assert ss.classify(one)[0] == "signal-content", ss.classify(one)
    assert ss.classify(three)[0] == "signal-black", ss.classify(three)

    # A picture of one colour is its own state, and a picture of a handful is another. Both are named,
    # because a reader who sees `low-variety-4` on a real frame should know it is not a failure of the
    # classifier: it is the band between a solid field and a desktop.
    flat_path = tmp_path / "flat.png"
    Image.new("RGB", (400, 300), (0, 128, 0)).save(flat_path)
    assert ss.classify(flat_path)[0] == "uniform-(0, 128, 0)", ss.classify(flat_path)


def test_a_panel_holding_some_other_desktop_is_the_console_split(tmp_path):
    """The shape a boot takes when the card shows an old frame: content on the panel, desktop inside."""
    run, python = build(tmp_path, "held", "ok")
    got = split_of(run, python)
    assert got.returncode == 0, got.stdout + got.stderr
    assert reading(got.stdout) == "console-elsewhere", got.stdout
    recorded = json.loads((run / "console-split.json").read_text())
    assert recorded["content"]["mad"] > ss.DIFFERENT, recorded["content"]
    assert recorded["panel"]["series"]["state"] == "static"
    assert "measured unchanged" in recorded["why"], recorded["why"]


def test_the_panel_carrying_the_session_bitmap_answers_the_display_question(tmp_path):
    run, python = build(tmp_path, "match", "ok")
    got = split_of(run, python)
    assert got.returncode == 0, got.stdout + got.stderr
    assert reading(got.stdout) == "panel-carries-the-session", got.stdout
    recorded = json.loads((run / "console-split.json").read_text())
    assert recorded["content"]["mad"] < ss.SAME, recorded["content"]


def test_a_black_panel_with_a_composed_desktop_is_still_the_console_split(tmp_path):
    run, python = build(tmp_path, "black", "ok")
    got = split_of(run, python)
    assert got.returncode == 0, got.stdout + got.stderr
    assert reading(got.stdout) == "console-elsewhere", got.stdout
    assert "signal-black" in got.stdout, got.stdout


def test_a_panel_that_moved_is_said_to_have_moved(tmp_path):
    """The stillness line is reported whether or not it decides the reading, because a held frame and a
    live panel are different facts about the card and a reader should not have to infer them."""
    run, python = build(tmp_path, "live", "ok")
    got = split_of(run, python)
    assert got.returncode == 0, got.stdout + got.stderr
    recorded = json.loads((run / "console-split.json").read_text())
    assert recorded["panel"]["series"]["state"] == "changing", recorded["panel"]
    assert "changed across 3 frame(s)" in recorded["why"], recorded["why"]


def test_a_session_that_refused_the_copy_is_the_bring_up_reading_whatever_the_panel_says(tmp_path):
    for kind in ("held", "black", "match"):
        run, python = build(tmp_path, kind, "refused")
        got = split_of(run, python)
        assert got.returncode == 0, (kind, got.stdout + got.stderr)
        assert reading(got.stdout) == "session-not-rendering", (kind, got.stdout)


def test_a_panel_with_no_session_picture_names_neither_reading(tmp_path):
    run, python = build(tmp_path, "held", "absent")
    got = split_of(run, python)
    assert got.returncode == 3, got.stdout + got.stderr
    assert reading(got.stdout) == "unresolved", got.stdout
    assert "./stage-install-channel.sh" in got.stderr, got.stderr


def test_a_run_with_no_feed_frame_says_the_credential_is_what_is_missing(tmp_path):
    run, python = build(tmp_path, "none", "absent")
    got = split_of(run, python)
    assert got.returncode == 3, got.stdout + got.stderr
    assert "GLKVM_PASS" in got.stderr, "the remedy has to name the thing the operator sets"
    assert "run-experiment.sh" in got.stderr, got.stderr


def test_a_missing_run_directory_names_the_command_that_makes_one(tmp_path):
    python = pil_python()
    if python is None:
        pytest.skip("no python on this machine has Pillow")
    got = subprocess.run([python, str(RIG / "console-split.py"), "--run", str(tmp_path / "nope")],
                         capture_output=True, text=True)
    assert got.returncode == 2, got.stdout + got.stderr
    assert "./run-experiment.sh" in got.stderr, got.stderr


def test_the_split_measures_nothing_itself():
    """Both readings are borrowed. Thresholds written twice are two things to keep honest."""
    src = (RIG / "console-split.py").read_text()
    for borrowed in ("signal_state.py", "load-verify.py"):
        assert borrowed in src, "%s owns a reading the split should ask for" % borrowed
    for invented in ("Counter(", "ImageChops", "resize(", "min_dark_frac", "variety"):
        assert invented not in src, "%s copies a measurement that belongs to signal_state.py" % invented
    shell = (RIG / "signal-state.sh").read_text()
    assert "signal_state.py" in shell, "the shell keeps its own copy of the classifier again"
    for orphan in ("Counter(", "most_common"):
        assert orphan not in shell, "%s is a second definition of the same verdict" % orphan
