"""The attribution row judge (plan/0012/REMEDIATION.md decision 3).

A row is one boot, graded from its own files: INVALID when the KD log carries `pDriver at fault`
(a crash is never a pass or a hang), PASS when the boot reaches `ipnat.sys`, HANG when it carries
the hang fingerprint (the timeout with no bugcheck, `ati2mtag.sys` loaded, no `ipnat.sys` line),
UNJUDGED otherwise. The guard's `armed:` line is recorded, and a boot that never armed does not
count as a row.

The two runs in work/runs/invalid-20261215 are the first real inputs: both crashed in the grafted
stub at section offset 0x87c000 with bugcheck 0x50 parameter 8.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
JUDGE = RIG / "attribution-row-judge.py"
INVALID = RIG / "work" / "runs" / "invalid-20261215"
EVIDENCE = RIG / "work" / "evidence" / "attribution-20261215"

ARMED = "armed: power limit 216 W, pair 2 (0x210/0x214), thresholds 90/95 C\n"
REFUSED = "refused: the SMC clock is off, so a pair-2 read is not guaranteed to fetch anything; the guard arms only while the firmware's clock is on\n"


def run(run_dir, guard_log):
    # The fixtures are unsealed recorded-row shapes; the legacy flag is the explicit way to read
    # them and the verdict names it (plan/0013#evidence-sealed-at-guest-end).
    r = subprocess.run([sys.executable, str(JUDGE), str(run_dir), "--guard-log", str(guard_log),
                        "--legacy"], capture_output=True, text=True)
    doc = None
    if r.stdout.strip():
        doc = json.loads(r.stdout)
    return r, doc


def bootlog_lines(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\r\n".join(lines) + "\r\n"
    path.write_bytes(text.encode("utf-16-le"))


def make_run(tmp_path, name, outcome="measured-shutdown", bootlog=None, kdc=""):
    run_dir = tmp_path / "runs" / name
    (run_dir / "evidence" / "WINDOWS").mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"name": name, "outcome": outcome,
                                                   "timeout_seconds": 600}))
    (run_dir / "kdc-live.log").write_text(kdc)
    if bootlog is not None:
        bootlog_lines(run_dir / "evidence" / "WINDOWS" / "ntbtlog.txt", bootlog)
    guard = tmp_path / ("%s.guard.log" % name)
    guard.write_text(ARMED)
    return run_dir, guard


PASS_LOG = ["Loaded driver \\SystemRoot\\system32\\DRIVERS\\mouhid.sys",
            "Loaded driver \\??\\D:\\drv\\ati2mtag.sys",
            "Did not load driver \\SystemRoot\\system32\\DRIVERS\\ipnat.sys"]
HANG_LOG = ["Loaded driver \\SystemRoot\\system32\\DRIVERS\\kbdhid.sys",
            "Loaded driver \\SystemRoot\\system32\\DRIVERS\\mouhid.sys",
            "Loaded driver \\??\\D:\\drv\\ati2mtag.sys"]

FAULT_KDC = (
    "[13:20:50] PRINT '\\n*** Fatal System Error: 0x00000050\\n"
    "                       (0xFFFFFADFAB7C3000,0x0000000000000008,0xFFFFFADFAB7C3000,"
    "0x0000000000000000)\\n\\n'\n"
    "[13:20:50] PRINT 'pDriver at fault: \\r\\n***  ati2mtag.sys - Address FFFFFADFAB7C3000 "
    "base at FFFFFADFAAF47000, DateStamp 52c905a5\\r\\n.\\n'\n"
)


def test_a_pass_row(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-x", bootlog=PASS_LOG)
    r, doc = run(run_dir, guard)
    assert r.returncode == 0, r.stdout + r.stderr
    assert doc["outcome"] == "PASS"
    assert doc["guard_armed"] is True
    assert doc["ipnat_lines"] == 1


def test_a_hang_row(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r2-r3-x", outcome="timeout-killed", bootlog=HANG_LOG)
    r, doc = run(run_dir, guard)
    assert r.returncode == 0, r.stdout + r.stderr
    assert doc["outcome"] == "HANG"
    assert doc["guard_armed"] is True
    assert doc["ntbtlog_last"].endswith("ati2mtag.sys")


def test_a_crash_is_invalid_with_its_fault(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-y", outcome="timeout-killed",
                              bootlog=[""], kdc=FAULT_KDC)
    r, doc = run(run_dir, guard)
    assert r.returncode == 1, r.stdout + r.stderr
    assert doc["outcome"] == "INVALID"
    assert doc["fault"]["bugcheck"] == "0x00000050"
    assert doc["fault"]["parameters"][1] == "0x0000000000000008"
    assert doc["fault"]["address"] == "0xFFFFFADFAB7C3000"
    assert doc["fault"]["base"] == "0xFFFFFADFAAF47000"
    assert doc["fault"]["offset"] == "0x87c000"


def test_a_pass_without_an_armed_guard_is_unjudged(tmp_path):
    """call/0054 decision 3: a boot whose guard never armed is UNJUDGED and not counted."""
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-z", bootlog=PASS_LOG)
    guard.write_text(REFUSED * 3)
    r, doc = run(run_dir, guard)
    assert r.returncode == 1, r.stdout + r.stderr
    assert doc["outcome"] == "UNJUDGED"
    assert doc["guard_armed"] is False
    assert "guard-never-armed" in doc["flags"]


def test_a_boot_that_reaches_neither_is_unjudged(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-w", bootlog=["Loaded driver x.sys"])
    r, doc = run(run_dir, guard)
    assert r.returncode == 1
    assert doc["outcome"] == "UNJUDGED"


def test_a_missing_run_directory_is_an_input_error(tmp_path):
    r, _ = run(tmp_path / "nope", tmp_path / "nope.guard.log")
    assert r.returncode == 2


def test_the_two_known_crashed_runs_grade_invalid(tmp_path):
    cases = [("attr-r1-superset-20261215T125838Z", "0xFFFFFADFAB803000", "0xFFFFFADFAAF87000"),
             ("attr-r2-r3-20261215T132009Z", "0xFFFFFADFAB7C3000", "0xFFFFFADFAAF47000")]
    for run_name, expected_address, expected_base in cases:
        run_dir = INVALID / run_name
        if not (run_dir / "kdc-live.log").exists():
            pytest.skip("the invalid run is not on this machine")
        guard = tmp_path / (run_name + ".guard.log")
        guard.write_text(REFUSED)
        r, doc = run(run_dir, guard)
        assert r.returncode == 1, r.stdout + r.stderr
        assert doc["outcome"] == "INVALID"
        assert doc["fault"]["bugcheck"] == "0x00000050"
        assert doc["fault"]["parameters"][1] == "0x0000000000000008"
        assert doc["fault"]["address"] == expected_address
        assert doc["fault"]["base"] == expected_base
        assert doc["fault"]["offset"] == "0x87c000"
        assert doc["guard_armed"] is False




CAPTOR_EXC = ("[16:52:49]     CAPTOR catch: state=0x3030 pid=0x80800001 exc=0xc0000005 "
              "addr=0xfffffadfab0a17e3 at ati2mtag.sys+0x11a7e3\n")
CAPTOR_BREAK = ("[17:11:05]     CAPTOR catch: state=0x3030 pid=0x80800001 exc=0x80000003 "
                "addr=0xfffff8000104b350 at ntoskrnl+0x4b350\n")


def test_a_captor_exception_catch_is_invalid(tmp_path):
    """Measured 2026-12-15: the guest froze on a first-chance access violation in our stub; the
    captor logged it and the KD link stopped. That is a fault, never a hang."""
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-v", outcome="timeout-killed",
                              bootlog=[""], kdc=CAPTOR_EXC)
    r, doc = run(run_dir, guard)
    assert r.returncode == 1, r.stdout + r.stderr
    assert doc["outcome"] == "INVALID"
    assert doc["fault"]["exception"] == "0xc0000005"
    assert doc["fault"]["driver"] == "ati2mtag.sys"
    assert doc["fault"]["offset"] == "0x11a7e3"


def test_a_breakpoint_catch_is_not_a_fault(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-u", bootlog=PASS_LOG,
                              kdc=CAPTOR_BREAK)
    r, doc = run(run_dir, guard)
    assert r.returncode == 0, r.stdout + r.stderr
    assert doc["outcome"] == "PASS"


def test_a_guard_abort_is_invalid_never_a_pass(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-t", bootlog=PASS_LOG)
    guard.write_text(ARMED + "abort: stop and quit sent to mon.sock (temperature 255000 mC is at or above the 95000 mC abort line)\n")
    r, doc = run(run_dir, guard)
    assert r.returncode == 1, r.stdout + r.stderr
    assert doc["outcome"] == "INVALID"
    assert doc["guard_armed"] is True
    assert doc["guard_aborted"] is True
    assert "guard abort" in doc["reason"]


def test_a_guard_that_died_after_arming_did_not_guard_the_boot(tmp_path):
    run_dir, guard = make_run(tmp_path, "attr-r1-superset-dead", bootlog=PASS_LOG)
    guard.write_text(ARMED + "Traceback (most recent call last):\nFileNotFoundError: x\n")
    _, doc = run(run_dir, guard)
    assert doc["outcome"] == "UNJUDGED" and "guard-never-armed" in doc["flags"]
    guard.write_text(ARMED + "Traceback (most recent call last):\nFileNotFoundError: x\n" + ARMED)
    _, doc = run(run_dir, guard)
    assert doc["outcome"] == "PASS"
