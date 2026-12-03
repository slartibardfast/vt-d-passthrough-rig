"""acceptance-reset-gate.py on synthetic sessions: the gate is read from the evidence, and a
failing second boot withholds it."""
import json
import subprocess
import sys
from pathlib import Path

from test_depth_matrix import trial

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "acceptance-reset-gate.py"
PASSING_SERIAL = "[    6.5] amdgpu 0000:00:04.0:Initialized amdgpu\n"


def complete_run(launcher, passing):
    """Give the run directory the files a real one has, and a clean or failing guest log."""
    run = Path(launcher.read_text().split("run directory: ")[1].splitlines()[0])
    (run / "qemu-binary.txt").write_text("qemu-binary /usr/bin/qemu-system-x86_64\nqemu-sha256 " + "a" * 64 + "\n")
    (run / "qemu-argv.txt").write_text("qemu-system-x86_64 -append console=tty0 linuxref.driver=amdgpu -device vfio-pci,host=02:00.0\n")
    (run / "report.txt").write_text("fb0: amdgpudrmfb frame buffer device\n2560x1440\n")
    (run / "serial.log").write_text(PASSING_SERIAL if passing else PASSING_SERIAL + "[    6.6] amdgpu 0000:00:04.0: *ERROR* ring comp_1.0.1 test failed (-110)\n")


def session(tmp_path, second_boot_passes):
    s = tmp_path / "session"
    s.mkdir()
    (s / "first-boot.launcher.txt").write_text(
        "start: 2026-12-03 19:53:11\nrun directory: %s\n/sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled\nend: 2026-12-03 19:56:12\n" % (tmp_path / "run0"))
    (tmp_path / "run0").mkdir()
    complete_run(s / "first-boot.launcher.txt", True)
    (s / "first-boot.journal.txt").write_text("depth: first boot pre\n")
    trial(s, "rung", "2026-12-03T19:56:29Z", True, {"gfx": "cleared"}, "reset", "rung", ["", "_no_smc"], second_boot_passes,
          "" if second_boot_passes else "*ERROR* ring comp_1.0.1 test failed (-110)")
    (s / "rung" / "reset.json").write_text(json.dumps({"mode": "reset", "scope": "gfx", "label": "rung", "steps": [],
                                                        "config_id_before": "1002:67b0", "config_id_after": "1002:67b0",
                                                        "before": {"smc_running": True}, "poll": {"reads": 9, "ffffffff_reads": 0}}))
    complete_run(s / "rung" / "boot.launcher.txt", second_boot_passes)
    (s / "cold-boot-verification.txt").write_text("ok    boot id changed: 8c4af017 is now e36f1638\n")
    return s


def run(s):
    return subprocess.run([sys.executable, str(TOOL), str(s)], capture_output=True, text=True)


def test_the_gate_is_met_by_two_passing_boots_with_a_reset_between(tmp_path):
    proc = run(session(tmp_path, True))
    assert proc.returncode == 0, proc.stderr
    rep = json.loads((tmp_path / "session" / "acceptance.json").read_text())
    assert rep["gate"]["met"] is True and rep["gate"]["boots"] == ["first boot", "rung"]
    assert rep["host_boot_id"] == "e36f1638"
    assert all(b["result"] == "pass" for b in rep["boots"]) and rep["boots"][1]["amdgpu_module_parameters"] == 0
    assert rep["resets"][0]["method"] == "reset gfx" and rep["resets"][0]["pci_identity_before"] == "1002:67b0"
    assert rep["resets"][0]["smc_running_before"] is True


def test_a_failing_second_boot_withholds_the_gate(tmp_path):
    proc = run(session(tmp_path, False))
    assert proc.returncode == 1
    rep = json.loads((tmp_path / "session" / "acceptance.json").read_text())
    assert rep["gate"]["met"] is False and rep["boots"][1]["result"] == "fail"
    assert rep["boots"][1]["checks"]["connector_enabled"] is False and rep["boots"][1]["checks"]["zero_driver_errors"] is False
