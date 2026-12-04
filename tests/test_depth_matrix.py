"""depth-matrix.py on a synthetic session: run order, start states, and each row's verdicts."""
import csv
import json
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "depth-matrix.py"


def trial(session, name, at, smc_running, domains, mode, label, trace, enabled, guest_error,
          mmio_live=True, posted=None):
    d = session / name
    d.mkdir(parents=True)
    pre = {"time_utc": at, "smc": {"smc_running": smc_running}, "mmio_live": mmio_live}
    if posted is not None:
        pre["posted"] = posted                       # the v2.5 witness; older evidence has none
    (d / "pre.json").write_text(json.dumps(pre))
    (d / "diff.json").write_text(json.dumps({"domains": domains, "config_bytes_changed": []}))
    if mode:
        (d / "reset.json").write_text(json.dumps({"mode": mode, "scope": "gfx", "label": label, "poll": {"reads": 5, "ffffffff_reads": 0}}))
    run = d / "run"
    run.mkdir()
    (run / "trace.log").write_text("".join("vfio_quirk_ati_bonaire_reset%s 0000:02:00.0\n" % e for e in trace))
    (run / "serial.log").write_text("[    6.1] amdgpu 0000:00:04.0: %s\n" % guest_error)
    (d / "boot.launcher.txt").write_text(
        "run directory: %s\nlinux-reference: report written to /dev/vda (%d bytes)\n" % (run, 264000 if enabled else 320000)
        + ("/sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled\n" if enabled else ""))
    (d / "boot.journal.txt").write_text("Dec 03 18:00:00 rope depth: x pre\n")


def test_rows_follow_the_run_order_and_carry_each_verdict(tmp_path):
    session = tmp_path / "session"
    trial(session, "zeta", "2026-12-03T18:40:00Z", False, {"gfx": "partial 2/4"}, "softreset", "soft-reset", ["", "_no_smc"], False, "*ERROR* ring comp_1.0.0 test failed (-110)")
    trial(session, "alpha", "2026-12-03T18:34:00Z", True, {"gfx": "untouched"}, None, None, ["", "_done"], False, "*ERROR* ring sdma0 test failed (-110)")
    (session / "first-boot.launcher.txt").write_text("linux-reference: report written to /dev/vda (264995 bytes)\n/sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled\n")
    csv_path = tmp_path / "matrix.csv"
    proc = subprocess.run([sys.executable, str(TOOL), str(session), "--csv", str(csv_path)], capture_output=True, text=True, check=True)
    rows = list(csv.DictReader(csv_path.open()))
    assert [r["trial"] for r in rows] == ["alpha", "zeta"]          # by pre snap time, not by name
    assert [r["start_state"] for r in rows] == ["after-pass", "after-fail"]
    assert rows[0]["rung"] == "nothing" and rows[0]["smc_running_before"] == "True"
    assert rows[0]["quirk_trace"] == "done" and rows[1]["quirk_trace"] == "no_smc"
    assert rows[0]["function"] == "fail" and "sdma0" in rows[0]["guest_line"]
    assert rows[1]["depth"] == "gfx=partial 2/4" and rows[1]["rung"] == "softreset gfx"
    assert "alpha: guest: amdgpu 0000:00:04.0: *ERROR* ring sdma0 test failed (-110)" in proc.stdout


def test_posted_before_reads_the_new_witness_and_falls_back_on_old_evidence(tmp_path):
    """v2.5 records `posted` beside `mmio_live`, so an older row keeps its meaning."""
    session = tmp_path / "session"
    trial(session, "old-evidence", "2026-12-04T09:00:00Z", True, {"gfx": "untouched"},
          None, None, [], True, "*ERROR* ring sdma0 test failed (-110)")
    trial(session, "new-evidence", "2026-12-04T09:10:00Z", True, {"gfx": "untouched"},
          None, None, [], True, "*ERROR* ring sdma0 test failed (-110)",
          mmio_live=True, posted=False)
    csv_path = tmp_path / "matrix.csv"
    subprocess.run([sys.executable, str(TOOL), str(session), "--csv", str(csv_path)],
                   capture_output=True, text=True, check=True)
    rows = {r["trial"]: r for r in csv.DictReader(csv_path.open())}
    assert rows["old-evidence"]["posted_before"] == "True"        # the only witness it carries
    assert rows["new-evidence"]["posted_before"] == "False"       # an unposted card...
    assert rows["new-evidence"]["mmio_live_before"] == "True"     # ...on a live path
