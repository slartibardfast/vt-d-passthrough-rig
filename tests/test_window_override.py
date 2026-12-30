"""The closed hardware window, and the owner's word that opens it.

The window (06:15 to 12:00 UTC) shares the machine. The owner may open it early: `WINDOW_OPENED_BY`
names whose word and when, both scripts honour it, and the run record keeps it. Unset, the refusal
stands. Nothing here boots: the launcher is given no golden, and the ladder's function is run alone.
"""
import os
import subprocess
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent


def launcher(**extra):
    env = {k: v for k, v in os.environ.items() if k != "WINDOW_OPENED_BY"}
    env.update(WINDOW_NOW="1030", PRINT_ONLY="1", **extra)
    return subprocess.run(["bash", str(RIG / "run-experiment.sh"), "--dry-run", "--name", "window",
                           "--golden", "/nonexistent", "--channel", "/nonexistent"],
                          capture_output=True, text=True, env=env)


def ladder_open(**extra):
    src = (RIG / "attribution-ladder.sh").read_text()
    body = src[src.index("in_window() {"):]
    body = body[:body.index("\n}\n") + 3]
    env = {k: v for k, v in os.environ.items() if k not in ("WINDOW_OPENED_BY", "WINDOW_NOW")}
    env.update(extra)
    # a stand-in clock at 10:30, the closed window
    clock = 'date() { case "$*" in *%H%M*) echo 1030;; *%H*) echo 10;; *%M*) echo 30;; esac; }\n'
    return subprocess.run(["bash", "-c", clock + body + "in_window"], env=env).returncode == 0


def test_the_closed_window_still_refuses():
    r = launcher()
    assert r.returncode == 2
    assert "window is closed" in r.stderr
    assert not ladder_open()


def test_the_owners_word_opens_it():
    r = launcher(WINDOW_OPENED_BY="owner 2026-12-30")
    assert "window is closed" not in r.stderr
    assert "opened by owner 2026-12-30" in r.stderr
    assert ladder_open(WINDOW_OPENED_BY="owner 2026-12-30")


def test_the_run_record_keeps_the_word():
    src = (RIG / "run-experiment.sh").read_text()
    assert 'amend "window_opened_by=$WINDOW_OPENED_BY"' in src
