"""check-smc-reset.py on synthetic evidence: the SMC started, the config reset ran, registers moved.

The fixtures are written here and stand in for no hardware run. They pin what the reset boot must
show before it counts (plan/0011#reset-the-card-with-the-smc-running).
"""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
CHECK = RIG / "check-smc-reset.py"

BASE = {
    "GRBM_STATUS": 0xA0003028, "CP_STAT": 0x94008200, "CP_STALLED_STAT1": 0xC00,
    "CP_STALLED_STAT2": 0, "CP_STALLED_STAT3": 0, "CP_ME_CNTL": 0, "CP_MEC_CNTL": 0x40000000,
    "RLC_CNTL": 1, "CP_RB0_BASE": 0xFF002190, "CP_RB0_CNTL": 0x90A,
    "CP_RB0_WPTR": 0x500, "CP_RB0_RPTR": 0, "CP_PFP_UCODE_ADDR": 0,
    "CP_ME_RAM_WADDR": 0, "VM_CONTEXT0_CNTL": 1, "VM_CONTEXT0_PAGE_TABLE_BASE_ADDR": 0xF400A00,
    "VM_CONTEXT0_PAGE_TABLE_START_ADDR": 0xFF00000, "VM_CONTEXT0_PAGE_TABLE_END_ADDR": 0xFF3FFFF,
    "VM_CONTEXT1_PROTECTION_FAULT_STATUS": 0, "VM_0x14D8": 0, "MC_VM_FB_LOCATION": 0xF4FFF400,
}

PROBE = "trace vfio_quirk_ati_bonaire_smc_probe 0000:02:00.0 clk=0x1 pc=0x0"
LOAD = "trace vfio_quirk_ati_bonaire_smc_load 0000:02:00.0 start=0x20000 size=0x1fdec offset=0x100"
START = "trace vfio_quirk_ati_bonaire_smc_start 0000:02:00.0 clk=0x0 pc=0x20123"
ACTION = "trace vfio_quirk_ati_bonaire_reset_action 0000:02:00.0 config"
PROOF = "trace vfio_quirk_ati_bonaire_reset_proof 0000:02:00.0 changed=3 of 8"


def evidence(tmp_path, traces, name="evidence.txt"):
    lines = []
    for _ in range(2):
        lines.append("sample")
        for reg, value in BASE.items():
            lines.append("reg %s 0x0000 0x%08X" % (reg, value))
    lines.append("guest dmesg amdgpu: ring gfx test failed (-110)")
    lines.append("guest /sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled")
    lines.append("glkvm WebRTC(FEC) H.264 | video 1280x1024 readyState 4")
    lines.append("qemu-sha256 " + "ab" * 32)
    lines.extend(traces)
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n")
    return path


def run(path):
    return subprocess.run([sys.executable, str(CHECK), str(path)], capture_output=True, text=True)


def test_the_full_reset_boot_passes(tmp_path):
    r = run(evidence(tmp_path, [PROBE, LOAD, START, ACTION, PROOF]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "smc after: clk=0x0 pc=0x20123 (running)" in r.stdout
    assert "reset proof: 3 of 8" in r.stdout
    assert r.stdout.strip().endswith("ok: the card was reset with the SMC running, and the reset moved registers")


def test_a_stopped_smc_after_the_start_fails(tmp_path):
    stopped = "trace vfio_quirk_ati_bonaire_smc_start 0000:02:00.0 clk=0x1 pc=0x20010"
    r = run(evidence(tmp_path, [PROBE, LOAD, stopped, ACTION, PROOF]))
    assert r.returncode == 1
    assert "not running after the start" in r.stdout


def test_a_missing_image_load_fails(tmp_path):
    r = run(evidence(tmp_path, [PROBE, START, ACTION, PROOF]))
    assert r.returncode == 1
    assert "x-radeon-smc-firmware" in r.stdout


def test_a_skipped_reset_fails(tmp_path):
    skipped = "trace vfio_quirk_ati_bonaire_reset_action 0000:02:00.0 no-smc"
    r = run(evidence(tmp_path, [PROBE, LOAD, START, skipped, PROOF]))
    assert r.returncode == 1
    assert "config was required" in r.stdout


def test_a_reset_that_moved_nothing_fails(tmp_path):
    still = "trace vfio_quirk_ati_bonaire_reset_proof 0000:02:00.0 changed=0 of 8"
    r = run(evidence(tmp_path, [PROBE, LOAD, START, ACTION, still]))
    assert r.returncode == 1
    assert "changed 0 of 8" in r.stdout


def test_a_missing_file_fails(tmp_path):
    r = run(tmp_path / "absent.txt")
    assert r.returncode == 1
    assert "missing evidence" in r.stdout


def test_usage_without_a_file(tmp_path):
    r = subprocess.run([sys.executable, str(CHECK)], capture_output=True, text=True)
    assert r.returncode == 2
    assert "usage:" in r.stderr
