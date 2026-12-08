"""The feed capture tool's rules, tested without a browser or a guest.

A photographed frame is evidence only if a reader can tell a live session from a held picture, and
only if the link number is not mistaken for the guest's mode. Those two rules are the whole reason
the tool exists, so they are the things pinned here.
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("feed_capture", (RIG / "feed-capture.py").as_posix())
fc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fc)

LIVE = {"w": 1280, "h": 1024, "rs": 4, "paused": False, "t": 14.6, "text": "Session"}
NO_SIGNAL = {"w": 0, "h": 0, "rs": 0, "paused": True, "t": 0.0, "text": "No HDMI signal detected"}


def test_a_record_carries_the_pair_that_separates_a_stream_from_a_held_picture():
    rec = fc.sidecar("feed-000000.png", "2026-11-17T22:55:00Z", LIVE)
    assert rec["paused"] is False, "paused is half of the liveness evidence"
    assert rec["current_time"] == 14.6, "currentTime is the other half"
    assert rec["captured_utc"].endswith("Z"), "the distance between two frames has to be readable"
    assert rec["signal"] is True


def test_the_kvm_no_signal_card_is_not_counted_as_output():
    rec = fc.sidecar("feed-000001.png", "2026-11-17T22:55:20Z", NO_SIGNAL)
    assert rec["signal"] is False, "the KVM's own card is not the guest's desktop"
    assert not fc.has_signal(NO_SIGNAL)
    assert fc.has_signal(LIVE)


def test_a_stream_that_reports_pixels_but_is_paused_is_not_signal():
    frozen = dict(LIVE, paused=True)
    assert not fc.has_signal(frozen), ("a paused element with a full timing is exactly a held "
                                       "frame, which is the failure this tool has to name")


def test_the_link_timing_is_recorded_and_named_as_the_link():
    rec = fc.sidecar("feed-000002.png", "2026-11-17T22:55:40Z", LIVE)
    assert rec["video_width"] == 1280 and rec["video_height"] == 1024
    assert "width" not in rec and "height" not in rec, ("a bare `width` here would be read as the "
                                                        "guest's mode, which is the mistake on record")
    text = (RIG / "feed-capture.py").read_text()
    assert "not the guest's desktop mode" in text, ("the tool has to say out loud what the number "
                                                   "is not, because a bare 1280x1024 reads as a mode")


def test_the_snapshot_lands_where_the_verdict_producer_looks(tmp_path):
    frame = tmp_path / "feed" / "feed-225500.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"\x89PNG fake")
    dest = fc.place_snapshot(tmp_path, frame)
    assert dest.parent == tmp_path, "desktop-evidence.py globs the run top level, not feed/"
    assert dest.read_bytes() == b"\x89PNG fake"


def test_the_binding_runs_from_the_ledger_alone_when_the_hold_ends_first(tmp_path):
    """The launcher stops the capture when the guest leaves, and the frame it took is still evidence."""
    run = tmp_path / "run"
    (run / "feed").mkdir(parents=True)
    records = [{"file": "feed-000001.png", "signal": False}, {"file": "feed-000002.png", "signal": True}]
    (run / "feed" / "feed.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (run / "feed" / "feed-000001.png").write_bytes(b"card")
    (run / "feed" / "feed-000002.png").write_bytes(b"desktop")
    got = subprocess.run([sys.executable, str(RIG / "feed-capture.py"), str(run), "--bind-snapshot"],
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    assert (run / "snapshot-feed-000002.png").read_bytes() == b"desktop", \
        "the frame carrying signal is the one bound, not the newest file"


def test_a_ledger_with_no_signal_frame_binds_nothing_and_says_so(tmp_path):
    run = tmp_path / "run"
    (run / "feed").mkdir(parents=True)
    (run / "feed" / "feed.jsonl").write_text(json.dumps({"file": "feed-000001.png", "signal": False}) + "\n")
    (run / "feed" / "feed-000001.png").write_bytes(b"card")
    got = subprocess.run([sys.executable, str(RIG / "feed-capture.py"), str(run), "--bind-snapshot"],
                         capture_output=True, text=True)
    assert got.returncode == 3, got.stdout + got.stderr
    assert "no frame carrying signal" in got.stderr, "the reader is told nothing was bound, and why"
    assert not list(run.glob("snapshot-*.png")), "a no-signal card is never promoted to a snapshot"


def test_the_login_is_reused_rather_than_restated():
    src = (RIG / "feed-capture.py").read_text()
    assert "glkvm-eyes.py" in src, "the login and its error meanings live in one file"
    assert "api/auth/login" not in src, "so the endpoint must not appear twice in the rig"


def test_the_capture_photographs_the_whole_window_unless_it_is_only_waiting_for_signal():
    """A hold needs frames from its end, and the old rule stopped after its first minute.

    The stop condition is a function rather than a line inside the loop so that the rule, which is the
    thing that was wrong, is the thing a test can reach without a browser and a live feed.
    """
    assert fc.keeps_going(0, 600, 99, 0), "a default capture keeps going long past three frames"
    assert not fc.keeps_going(0, 600, 3, 3), "a caller that is only waiting for the card stops when it wakes"
    assert not fc.keeps_going(600, 600, 0, 0), "the window still bounds the capture"
    assert fc.keeps_going(599, 600, 0, 3), "waiting for signal does not end the window early"


def test_the_launcher_leaves_the_whole_window_to_the_hold():
    """The launcher photographs during a hold, so it must not ask for the wait-for-signal rule."""
    src = (RIG / "run-experiment.sh").read_text()
    assert "--until-signal" not in src, \
        "the launcher asked feed-capture to stop early, which leaves the held session unphotographed"
    assert "feed-capture.py" in src and "--snapshot" in src


def test_an_idle_link_is_photographed_quickly_while_the_card_may_wake_and_slowly_after():
    """The window a console reading is judged on is the guest's first ten seconds, so frames have to be
    two seconds apart there. Both boots of 2026-12-08 were first photographed about 40 s in."""
    assert fc.gap(False, 0) == 2 and fc.gap(False, 119) == 2
    assert fc.gap(False, 120) == 25, "an idle link after the window is photographed as rarely as before"
    assert fc.gap(True, 0) == 20 and fc.gap(True, 900) == 20, "a live link keeps the hold's cadence"


def test_the_capture_says_when_it_is_armed_and_the_time_is_the_one_the_record_carries(tmp_path):
    ready = tmp_path / "run" / "feed" / "ready"
    when = fc.arm(ready)
    assert ready.is_file() and when == ready.read_text().strip() and when.endswith("Z")


def test_the_audit_says_whether_the_first_frame_preceded_the_guest(tmp_path):
    run = tmp_path / "run"
    (run / "feed").mkdir(parents=True)
    rows = [{"file": "feed-000000.png", "captured_utc": "2026-12-08T16:30:00Z", "signal": False},
            {"file": "feed-000002.png", "captured_utc": "2026-12-08T16:30:12Z", "signal": True}]
    (run / "feed" / "feed.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    audit = [sys.executable, str(RIG / "feed-capture.py"), str(run), "--audit"]

    (run / "run.json").write_text(json.dumps({"started": "2026-12-08T16:30:05Z",
                                               "feed_started": "2026-12-08T16:29:59Z"}))
    got = subprocess.run(audit, capture_output=True, text=True)
    assert got.returncode == 0, got.stdout + got.stderr
    assert "first frame 2026-12-08T16:30:00Z" in got.stdout
    assert "first frame with signal 2026-12-08T16:30:12Z" in got.stdout
    assert "feed armed 2026-12-08T16:29:59Z; guest started 2026-12-08T16:30:05Z" in got.stdout

    (run / "run.json").write_text(json.dumps({"started": "2026-12-08T16:29:50Z"}))
    got = subprocess.run(audit, capture_output=True, text=True)
    assert got.returncode == 1, "a first frame after the guest started is named, not passed"
    assert "feed armed not recorded" in got.stdout, "a run that never armed says so"

    (run / "run.json").write_text(json.dumps({"outcome": "booting"}))
    got = subprocess.run(audit, capture_output=True, text=True)
    assert got.returncode == 2, "no start time, no claim"
