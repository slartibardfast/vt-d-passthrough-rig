r"""The console split's table, and the two pictures it is read from.

The row exists because three boots graded the same display-path line and the two readings still standing
differ only in what the panel shows while the session composes something. So the tests are the four
combinations that a boot can actually produce, plus the two refusals: a run with no feed frame, and a run
directory that does not exist. The refusals matter as much as the readings, because naming a reading on
half the evidence would spend a boot to get it wrong.

The CLI tests need Pillow, and the venv does not have it, so they run under whichever interpreter does,
exactly as the witness's bitmap test does.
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

# `panel_side` needs Pillow in the interpreter running the test, and the venv does not have it. The CLI
# tests get around this by running the tool under whichever interpreter does, so only this one is marked.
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


def build(tmp_path, panel, desktop):
    run = tmp_path / ("run-%s-%s" % (panel, desktop))
    python = pil_python()
    if python is None:
        pytest.skip("no python on this machine has Pillow, so the two pictures cannot be built")
    made = subprocess.run([python, str(RIG / "tests" / "console_split_fixture.py"), "--out", str(run),
                           "--panel", panel, "--desktop", desktop], capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    return run, python


def split_of(run, python, *extra):
    return subprocess.run([python, str(RIG / "console-split.py"), "--run", str(run)] + list(extra),
                          capture_output=True, text=True)


def reading(out):
    lines = [l.strip() for l in out.splitlines() if l.startswith("split")]
    return lines[0].split(None, 1)[1] if lines else ""


def test_the_table_names_the_reading_for_each_pair_of_answers():
    """The table is what a boot is decided by, so it is checked without an image library in the way."""
    named = [
        ({"state": "content"}, {"state": "PASS", "marker": ""}, "panel-carries-the-session"),
        ({"state": "black"}, {"state": "PASS", "marker": ""}, "console-elsewhere"),
        ({"state": "content"}, {"state": "FAIL", "marker": "no-drawable-surface"},
         "session-not-rendering"),
        ({"state": "black"}, {"state": "FAIL", "marker": "no-drawable-surface"},
         "session-not-rendering"),
        ({"state": "no-inset"}, {"state": "PASS", "marker": ""}, "unresolved"),
        ({"state": "content"}, {"state": "UNWITNESSED", "marker": "no-witness"}, "unresolved"),
        ({"state": "black"}, {"state": "UNWITNESSED", "marker": "no-witness"}, "unresolved"),
    ]
    for panel, guest, want in named:
        got, why = cs.split(panel, guest)
        assert got == want, (panel, guest, got, want)
        assert why and len(why) > 30, "a reading without a sentence beside it is a label, not evidence"


@needs_pil
def test_the_panel_side_reads_the_way_the_frame_tool_already_reads(tmp_path):
    """A screen with nothing drawn has no glyph rows, and that is the frame tool's own verdict."""
    run, python = build(tmp_path, "black", "ok")
    panel = cs.panel_side(run / "snapshot-000001.png")
    assert panel["state"] == "black" and panel["glyph_rows"] == 0, panel
    assert panel["inset"] == "found", "the fixture would not be a frame at all without an inset"

    run, python = build(tmp_path / "drawn", "content", "ok")
    panel = cs.panel_side(run / "snapshot-000001.png")
    assert panel["state"] == "content" and panel["glyph_rows"] > 0, panel

    run, python = build(tmp_path / "chrome", "no-inset", "ok")
    assert cs.panel_side(run / "snapshot-000001.png")["state"] == "no-inset", \
        "a frame the classifier cannot place is reported as such rather than measured anyway"


def test_a_composed_desktop_on_a_black_panel_is_the_console_split(tmp_path):
    run, python = build(tmp_path, "black", "ok")
    got = split_of(run, python)
    assert got.returncode == 0, got.stdout + got.stderr
    assert reading(got.stdout) == "console-elsewhere", got.stdout
    assert "1 attached to the desktop" in got.stdout, got.stdout
    recorded = json.loads((run / "console-split.json").read_text())
    assert recorded["reading"] == "console-elsewhere"
    assert recorded["panel"]["sha256"] and recorded["session"]["marker"] == ""


def test_a_composed_desktop_on_a_live_panel_answers_the_display_question(tmp_path):
    run, python = build(tmp_path, "content", "ok")
    got = split_of(run, python)
    assert got.returncode == 0, got.stdout + got.stderr
    assert reading(got.stdout) == "panel-carries-the-session", got.stdout


def test_a_session_that_refused_the_copy_is_the_bring_up_reading_whatever_the_panel_says(tmp_path):
    for kind in ("content", "black"):
        run, python = build(tmp_path, kind, "refused")
        got = split_of(run, python)
        assert got.returncode == 0, got.stdout + got.stderr
        assert reading(got.stdout) == "session-not-rendering", (kind, got.stdout)


def test_a_black_panel_with_no_desktop_names_neither_reading(tmp_path):
    """The shape a run takes when the witness never ran: it must refuse, and say what it owes."""
    run, python = build(tmp_path, "black", "absent")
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
    """Both classifiers are borrowed. Thresholds written twice are two things to keep honest."""
    src = (RIG / "console-split.py").read_text()
    for borrowed in ("glkvm-frame-crop.py", "load-verify.py"):
        assert borrowed in src, "%s owns a reading the split should ask for" % borrowed
    for invented in ("min_dark_frac", "DARK =", "LIGHT =", "variety"):
        assert invented not in src, "%s copies a threshold that belongs to another file" % invented
