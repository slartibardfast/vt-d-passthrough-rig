"""The attribution ladder runner's row bookkeeping (plan/0012/REMEDIATION.md decision 3).

A row is done when its run directory exists and the row judge grades it PASS or HANG with the guard
armed. An INVALID run, an UNJUDGED run, and any directory parked under `invalid-*` are not judged
rows: the runner re-runs them. A skipped row does not consume the invocation's quota.

Nothing here boots: every invocation is `--dry-run`, which reads the tree and prints what it would
run. The paths are overridden by environment variables so the test never touches the real row.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
RUNNER = RIG / "attribution-ladder.sh"
ARMED = "armed: power limit 216 W, pair 2 (0x210/0x214), thresholds 90/95 C\n"
REFUSED = "refused: the SMC clock is off, so a pair-2 read is not guaranteed to fetch anything\n"
PASS_LOG = ["Loaded driver \\??\\D:\\drv\\ati2mtag.sys",
            "Did not load driver \\SystemRoot\\system32\\DRIVERS\\ipnat.sys"]
FAULT_KDC = (
    "[13:20:50] PRINT '\\n*** Fatal System Error: 0x00000050\\n"
    "                       (0xFFFFFADFAB7C3000,0x0000000000000008,0xFFFFFADFAB7C3000,"
    "0x0000000000000000)\\n\\n'\n"
    "[13:20:50] PRINT 'pDriver at fault: \\r\\n***  ati2mtag.sys - Address FFFFFADFAB7C3000 "
    "base at FFFFFADFAAF47000, DateStamp 52c905a5\\r\\n.\\n'\n"
)


def make_run(runs, dirname, outcome="measured-shutdown", bootlog=None, kdc=""):
    run_dir = runs / dirname
    (run_dir / "evidence" / "WINDOWS").mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"name": dirname, "outcome": outcome,
                                                   "timeout_seconds": 600}))
    (run_dir / "kdc-live.log").write_text(kdc)
    if bootlog is not None:
        text = "\r\n".join(bootlog) + "\r\n"
        (run_dir / "evidence" / "WINDOWS" / "ntbtlog.txt").write_bytes(text.encode("utf-16-le"))
    return run_dir


def order(tmp_path, rows):
    p = tmp_path / "order.tsv"
    p.write_text("row\tarm\tin_arm\n" + "".join("%s\t%s\t%s\n" % r for r in rows))
    return p


def run_ladder(tmp_path, n, order_path, runs, evidence):
    env = dict(os.environ,
               ATTR_ORDER=str(order_path),
               ATTR_RUNS=str(runs),
               ATTR_EVIDENCE=str(evidence),
               ATTR_CHANNELS=str(tmp_path / "channels"),
               ATTR_GOLDEN=str(tmp_path / "golden.qcow2"))
    r = subprocess.run(["bash", str(RUNNER), str(n), "--dry-run"], capture_output=True,
                       text=True, env=env)
    return r


def setup(tmp_path, rows):
    runs = tmp_path / "runs"
    evidence = tmp_path / "evidence"
    runs.mkdir()
    evidence.mkdir()
    (evidence / "row-1.guard.log").write_text(ARMED)
    (evidence / "row-2.guard.log").write_text(ARMED)
    (evidence / "row-3.guard.log").write_text(ARMED)
    (evidence / "row-4.guard.log").write_text(REFUSED)
    return order(tmp_path, rows), runs, evidence


ROWS = [(1, "superset", 6), (2, "r3", 10), (3, "r2", 3), (4, "r1", 3)]


def test_a_judged_pass_is_skipped_and_does_not_consume_the_quota(tmp_path):
    op, runs, ev = setup(tmp_path, ROWS)
    make_run(runs, "attr-r1-superset-20261215T000000Z", bootlog=PASS_LOG)
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skip row 1" in r.stdout
    assert "row 2: arm r3" in r.stdout, r.stdout
    assert "row 3" not in r.stdout and "row 4" not in r.stdout
    assert "ran 1 row(s)" in r.stdout


def test_an_invalid_existing_run_is_rerun_not_skipped(tmp_path):
    op, runs, ev = setup(tmp_path, ROWS)
    make_run(runs, "attr-r1-superset-20261215T000000Z", outcome="timeout-killed",
             bootlog=[""], kdc=FAULT_KDC)
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skip row 1" not in r.stdout
    assert "INVALID" in r.stdout and "row 1" in r.stdout
    assert "row 1: arm superset" in r.stdout
    assert "ran 1 row(s)" in r.stdout


def test_an_invalid_parked_directory_is_not_counted_as_judged(tmp_path):
    op, runs, ev = setup(tmp_path, ROWS)
    invalid = runs / "invalid-20261215"
    invalid.mkdir()
    make_run(invalid, "attr-r1-superset-20261215T000000Z", bootlog=PASS_LOG)
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skip row 1" not in r.stdout
    assert "row 1: arm superset" in r.stdout
    assert "ran 1 row(s)" in r.stdout


def test_a_pass_whose_guard_never_armed_is_not_skipped(tmp_path):
    """call/0054: a boot whose guard never armed is UNJUDGED and replaced, not counted."""
    op, runs, ev = setup(tmp_path, ROWS)
    (ev / "row-1.guard.log").write_text(REFUSED)
    make_run(runs, "attr-r1-superset-20261215T000000Z", bootlog=PASS_LOG)
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skip row 1" not in r.stdout
    assert "UNJUDGED" in r.stdout
    assert "row 1: arm superset" in r.stdout


def test_a_dry_run_leaves_an_invalid_run_in_place(tmp_path):
    op, runs, ev = setup(tmp_path, ROWS)
    d = make_run(runs, "attr-r1-superset-20261215T000000Z", kdc=FAULT_KDC)
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert r.returncode == 0, r.stdout + r.stderr
    assert d.exists(), "a dry run must not move the existing run directory"


def test_the_smc_trace_is_asked_for_only_when_named(tmp_path, monkeypatch):
    op, runs, ev = setup(tmp_path, ROWS)
    monkeypatch.delenv("ATTR_SMC_TRACE", raising=False)
    assert "--smc-trace" not in run_ladder(tmp_path, 1, op, runs, ev).stdout
    monkeypatch.setenv("ATTR_SMC_TRACE", "1")
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert "row 1: arm superset (#6) --smc-trace" in r.stdout, r.stdout
    assert "${ATTR_SMC_TRACE:+--smc-trace}" in RUNNER.read_text()


def test_the_display_package_rides_only_when_named_and_never_without_its_inf(tmp_path, monkeypatch):
    op, runs, ev = setup(tmp_path, ROWS)
    monkeypatch.delenv("ATTR_DISPLAY_PACKAGE", raising=False)
    monkeypatch.delenv("ATTR_DISPLAY_INF", raising=False)
    assert "--display-package" not in run_ladder(tmp_path, 1, op, runs, ev).stdout
    monkeypatch.setenv("ATTR_DISPLAY_PACKAGE", "/pkg")
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert r.returncode == 2 and "ATTR_DISPLAY_INF" in r.stderr
    monkeypatch.setenv("ATTR_DISPLAY_INF", "/x.inf")
    r = run_ladder(tmp_path, 1, op, runs, ev)
    assert "--display-package /pkg --display-inf /x.inf" in r.stdout, r.stdout + r.stderr
    assert '"${DISPLAY_ARGS[@]}" > "$EVID' in RUNNER.read_text()
