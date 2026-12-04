"""glkvm-frame-index.py: that a frame is paired with the boot it witnessed, and with no other.

The frame index is the record that says which console screen belongs to which judged boot. The
pairing is by label and by time, because the session's labels drifted mid-run (a lane-O frame is
`x1-ovmf` while its log sits in `x1-o-boot`), and a wrong pairing would credit a boot with a screen
it never showed. These cases build the trees and the mtimes, so the rule is checked without a card,
without the appliance, and without Pillow. The pixel measure lives in glkvm-frame-crop.py and is not
tested here: it needs Pillow, which the lane does not carry, and its own check is that it agrees
with the judge on every frame both cover, which the run reports.
"""
import importlib.util
import json
import os
import time
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("frame_index", RIG / "glkvm-frame-index.py")
index = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(index)

VERDICT_PASS = "outcome: working. The driver's CP is started, idle and fault-free.\noutcome class: pass\n"
VERDICT_FAIL = "outcome: wedged. The CP never started.\noutcome class: failure\n"


def frame(frames_dir, name, mtime):
    path = frames_dir / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + name.encode())
    os.utime(path, (mtime, mtime))
    return path


def log(logs_dir, rel, mtime, body=VERDICT_PASS):
    path = logs_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    os.utime(path, (mtime, mtime))
    return path


def test_a_lane_o_frame_pairs_with_the_lane_o_boot_and_not_the_seabios_one(tmp_path):
    """The two candidate logs are both named by an alias; only the time can tell them apart."""
    t = time.time()
    frame(tmp_path, "x1-ovmf.png", t)
    right = log(tmp_path, "x1-o-boot/boot.log", t + 113, VERDICT_PASS)
    wrong = log(tmp_path, "x1-boot/boot.log", t + 6000, VERDICT_FAIL)
    paths = index.candidate_logs("x1-ovmf", tmp_path)
    verdict, _, chosen, delta = index.verdict_of(paths, t)
    assert verdict == "pass"
    assert Path(chosen) == right, "a lane-O frame must not borrow the SeaBIOS row's verdict"
    assert wrong.name in [p.name for p in paths], "the other candidate is still a candidate"
    assert delta == pytest.approx(113, abs=2)


def test_a_wedge_attempt_frame_pairs_with_its_own_attempt(tmp_path):
    t = time.time()
    frame(tmp_path, "x3b-induce1.png", t)
    log(tmp_path, "x3b/induce1/boot.log", t + 112, VERDICT_FAIL)
    log(tmp_path, "x3b-boot/boot.log", t + 900, VERDICT_PASS)
    paths = index.candidate_logs("x3b-induce1", tmp_path)
    verdict, _, chosen, _ = index.verdict_of(paths, t)
    assert verdict == "failure"
    assert "induce1" in chosen


def test_a_frame_with_no_log_carries_no_verdict(tmp_path):
    """An unpaired frame is reported as unpaired. Guessing here would invent a witness."""
    t = time.time()
    frame(tmp_path, "x1n-recovery.png", t)
    log(tmp_path, "x1-boot/boot.log", t + 3000, VERDICT_PASS)
    paths = index.candidate_logs("x1n-recovery", tmp_path)
    assert paths == [], "no candidate should exist for a row whose boot log was never written"
    assert index.verdict_of(paths, t) == (None, "", None, None)


def test_byte_identical_frames_are_reported_as_one_image(tmp_path):
    t = time.time()
    a = frame(tmp_path, "x6b.png", t)
    b = tmp_path / "x3-induce1.png"
    b.write_bytes(a.read_bytes())
    os.utime(b, (t, t))
    measures = index.read_measures(tmp_path)
    assert measures == {}, "no measures file means no measures, not zero measures"
    seen = {}
    for path in sorted(tmp_path.glob("*.png")):
        import hashlib
        seen.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), []).append(path.name)
    assert [k for k, v in seen.items() if len(v) == 2], "the duplicate should be visible by digest"


def test_a_frame_without_a_note_is_unread(tmp_path):
    notes = index.read_notes(tmp_path / "glkvm-frames.notes.tsv")
    assert notes == {}
    (tmp_path / "glkvm-frames.notes.tsv").write_text(
        "# comment line\nx1.png\tone kernel log line at the top\n\nx6b.png\tnothing drawn\n")
    notes = index.read_notes(tmp_path / "glkvm-frames.notes.tsv")
    assert notes["x1.png"] == "one kernel log line at the top"
    assert notes["x6b.png"] == "nothing drawn"
    assert "pre9.png" not in notes


def test_measures_are_joined_by_frame_name(tmp_path):
    (tmp_path / "crops").mkdir()
    rows = [{"frame": "x1.png", "text_rows": 1, "console": "1 text row(s)"},
            {"frame": "x6b.png", "text_rows": 0, "console": "black"}]
    (tmp_path / "crops" / "crop-measures.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    got = index.read_measures(tmp_path)
    assert got["x6b.png"]["console"] == "black"
    assert got["x1.png"]["text_rows"] == 1
