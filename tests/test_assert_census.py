"""The PowerPlay assert census per site (plan/0013#the-assert-census-per-site).

assert-census.py counts each PowerPlay assert/warning site (`<file>.c[<line>]`) as LINES in each
run's kernel print log, aggregates per arm (the arm from the run's run.json name, else the
attribution order file), and names the log and its sha256 per run. On the attribution row's runs
the record's figure is 42 lines of cislands_hwmgr.c[6696] in bare, r3 and superset alike.

The parser is pinned on a synthetic log; the real-run test reads work/runs/attr-* and skips with a
named reason when the evidence directory is absent.
"""
import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "assert-census.py"
ATTR_RUNS = RIG / "work" / "runs"

spec = importlib.util.spec_from_file_location("assert_census", TOOL)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)

PP = '] PRINT "%s%s[PP_PowerPlay]: %s  -- %s\\n"\n'


def make_run(tmp_path, name, lines, run_json=None):
    run_dir = tmp_path / name
    run_dir.mkdir(parents=True)
    (run_dir / "kdc-live.log").write_text("".join(lines))
    if run_json is not None:
        (run_dir / "run.json").write_text(json.dumps(run_json))
    return run_dir


def test_parser_counts_lines_per_site_key_and_ignores_non_powerplay_text():
    text = "".join([
        PP % ("", "Error", "cislands_hwmgr.c[6696]", "Assertion '*vddc < 0xff01' has failed"),
        PP % ("", "Error", "cislands_hwmgr.c[6696]", "Assertion '*vddc < 0xff01' has failed"),
        PP % ("e", "Error", "cislands_hwmgr.c[6696]", "Assertion '*vddc < 0xff01' has failed"),
        PP % ("z", "Warning", "cislands_thermal.c[433]", "'(x)' is false"),
        PP % ("", "Warning", "cislands_hwmgr.c[612]", "'a == b' is false"),
        PP % ("", "Warning", "cislands_hwmgr.c[613]", "'a == b' is false"),
        PP % ("", "Warning", "powerplay.c[191]", "'x' is false"),
        PP % ("", "Error", "cislands_powertune.c[209]", "Assertion '0' has failed"),
        PP % ("", "Error", "cislands_hwmgr.c[2660]", "Assertion 'x' has failed"),
        PP % ("", "Error", "cislands_hwmgr.c[6179]", "Assertion 'y' has failed"),
        # Not PowerPlay: same shape, another component.
        '[10:00:00] PRINT "Error[KMD]: other.c[12]  -- Assertion failed\\n"\n',
        # Prose mention without the PowerPlay print shape.
        "note: cislands_hwmgr.c[6696] is the leakage assert\n",
    ])
    counts = ac.parse_sites(text)
    assert counts["cislands_hwmgr.c[6696]"] == 3
    assert counts["cislands_thermal.c[433]"] == 1
    assert counts["cislands_hwmgr.c[612]"] == 1
    assert counts["cislands_hwmgr.c[613]"] == 1
    assert counts["powerplay.c[191]"] == 1
    assert counts["cislands_powertune.c[209]"] == 1
    assert counts["cislands_hwmgr.c[2660]"] == 1
    assert counts["cislands_hwmgr.c[6179]"] == 1
    assert "other.c[12]" not in counts


def test_arm_comes_from_run_json_name_or_field_or_order_file(tmp_path):
    order = tmp_path / "order.tsv"
    order.write_text("row\tarm\tin_arm\n1\tr3\t10\n")
    r1 = make_run(tmp_path, "attr-r10-bare-20261215T000000Z", [],
                  {"name": "attr-r10-bare"})
    r2 = make_run(tmp_path, "custom", [], {"name": "custom", "arm": "r1"})
    r3 = make_run(tmp_path, "attr-r1-mystery-20261215T000000Z", [], {"name": "mystery"})
    rows = ac.read_order(str(order))
    assert ac.arm_of(str(r1), rows) == "bare"
    assert ac.arm_of(str(r2), rows) == "r1"
    assert ac.arm_of(str(r3), rows) == "r3"


def test_per_arm_table_sums_lines_and_per_run_names_log_and_sha256(tmp_path):
    l1 = [PP % ("", "Error", "cislands_hwmgr.c[6696]", "Assertion failed")] * 2
    l2 = [PP % ("", "Error", "cislands_hwmgr.c[6696]", "Assertion failed")] * 3 + \
         [PP % ("", "Warning", "cislands_thermal.c[433]", "x")]
    r1 = make_run(tmp_path, "attr-r1-bare-x", l1, {"name": "attr-r1-bare"})
    r2 = make_run(tmp_path, "attr-r2-bare-x", l2, {"name": "attr-r2-bare"})
    runs, arms = ac.census([str(r1), str(r2)])
    assert arms["bare"]["runs"] == 2
    assert arms["bare"]["sites"]["cislands_hwmgr.c[6696]"] == 5
    assert arms["bare"]["sites"]["cislands_thermal.c[433]"] == 1
    for row, run_dir in zip(runs, (r1, r2)):
        assert row["log"] == "kdc-live.log"
        expect = hashlib.sha256((run_dir / "kdc-live.log").read_bytes()).hexdigest()
        assert row["sha256"] == expect
    out = subprocess.run([sys.executable, str(TOOL), str(r1), str(r2)],
                         capture_output=True, text=True)
    assert out.returncode == 0
    assert "cislands_hwmgr.c[6696]\t2" in out.stdout
    assert "# arm bare\t2 runs" in out.stdout


def test_a_run_with_no_log_is_reported_not_dropped(tmp_path):
    run_dir = tmp_path / "attr-r1-bare-nolog"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(json.dumps({"name": "attr-r1-bare"}))
    runs, arms = ac.census([str(run_dir)])
    assert runs[0]["log"] is None
    assert arms["bare"]["runs"] == 1
    assert not arms["bare"]["sites"]


EVV_UNREAD_ARMS = ("bare", "r1", "r2", "r3", "superset", "smc-routing", "hawaii-mc")
EVV_READ_ARMS = ("evv-reader", "hawaii-powertune", "hawaii-superset", "hawaii-link",
                 "hawaii-tiling", "hawaii-lanes", "hawaii-fan")


def test_attribution_row_reproduces_42_lines_of_6696_in_bare_r3_superset():
    attr = sorted(ATTR_RUNS.glob("attr-*"))
    if not ATTR_RUNS.is_dir() or not attr:
        pytest.skip("work/runs/attr-* is absent; real run evidence is not committed")
    runs, arms = ac.census([str(d) for d in attr])
    with_log = [r for r in runs if r["log"]]
    assert with_log, "no attribution run carries a kernel print log"
    for row in with_log:
        arm = row["run"].split("-", 2)[2].rsplit("-", 1)[0]
        if arm in EVV_READ_ARMS:        # call/0065: the driver reads the voltages, so the site is silent
            assert "cislands_hwmgr.c[6696]" not in row["sites"], row["run"]
        elif arm in EVV_UNREAD_ARMS:
            assert row["sites"].get("cislands_hwmgr.c[6696]") == 42, row["run"]
    for arm in ("bare", "r3", "superset"):
        assert arms[arm]["runs"] > 0, "arm %s absent from the attribution runs" % arm
        assert arms[arm]["sites"]["cislands_hwmgr.c[6696]"] == 42 * arms[arm]["runs"], arm
    # The sha256 named per run matches the log on disk.
    for row in with_log:
        log = ATTR_RUNS / row["run"] / row["log"]
        assert row["sha256"] == hashlib.sha256(log.read_bytes()).hexdigest(), row["run"]
