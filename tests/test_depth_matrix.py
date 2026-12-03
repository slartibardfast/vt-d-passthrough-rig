"""depth-matrix.py on a synthetic session: run order, start states, and each row's verdicts."""
import csv
import json
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "depth-matrix.py"


def trial(session, name, at, smc_running, domains, mode, label, trace, enabled, guest_error):
    d = session / name
    d.mkdir(parents=True)
    (d / "pre.json").write_text(json.dumps({"time_utc": at, "smc": {"smc_running": smc_running}, "mmio_live": True}))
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
