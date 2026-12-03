"""The host-session checker and the reset-proof checker (plan/0011)."""
import importlib.util
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent


def run(script, *args):
    return subprocess.run([sys.executable, str(RIG / script), *map(str, args)],
                          capture_output=True, text=True)


def test_launches_before_counts_only_runs_that_reached_the_card(tmp_path):
    spec = importlib.util.spec_from_file_location("chs", RIG / "check-host-session.py")
    chs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chs)
    import datetime
    t0 = datetime.datetime(2026, 11, 30, 23, 44, 39)
    stamps = ["20261201T000100Z", "20261201T000200Z", "20261201T000300Z", "20261201T000400Z"]
    for s in stamps:
        d = tmp_path / ("linux-reference-" + s)
        d.mkdir()
        (d / "qemu-stdout.log").write_text("qemu-system-x86_64: unknown property" if s.endswith("0100Z") else "")
    when = datetime.datetime.strptime(stamps[-1], "%Y%m%dT%H%M%SZ")
    assert chs.launches_before(when, t0, tmp_path) == 2


def test_session_falls_between_the_boot_timestamps():
    spec = importlib.util.spec_from_file_location("chs", RIG / "check-host-session.py")
    chs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chs)
    import datetime
    boots = ["-1 6f7a Tue 2026-11-30 23:44:39 UTC Wed 2026-12-02 10:00:00 UTC"]
    assert chs.host_session(datetime.datetime(2026, 12, 1), boots)[0].year == 2026
    assert chs.host_session(datetime.datetime(2026, 11, 1), boots)[0] is None


def test_usage_requires_a_session_directory():
    r = run("check-reset-proof.py")
    assert r.returncode == 2 and "Usage: check-reset-proof.py <session-evidence-dir>" in r.stderr


def test_a_missing_directory_fails(tmp_path):
    r = run("check-reset-proof.py", tmp_path / "no-such-session")
    assert r.returncode == 1 and "not a session evidence directory" in r.stdout


def test_a_session_without_sums_is_named(tmp_path):
    (tmp_path / "qemu-sequence").mkdir()
    r = run("check-reset-proof.py", tmp_path)
    assert r.returncode == 1 and "note: no SHA256SUMS" in r.stdout
    assert "FAIL no reset trial in the session directory" in r.stdout

# The checker's former interface judged a QEMU trace file against the all-ones
# first-read criterion; the operator reworded the criterion to the fingerprint proof
# (the 2026-12-03 depth sessions measured that no all-ones read occurs on this card),
# and the interface became a session evidence directory. The trace-file fixtures and
# their four tests retired with that interface; the session-directory rules live in
# tests/test_reset_proof.py.
