"""check-build-stage.py on synthetic evidence: a stage is only read beside its binary.

The fixtures are written here and stand in for no hardware run. They pin the rule the campaign
leans on: two boots can share a stage or differ in it, and a file that cannot name its binary is
refused rather than compared (plan/0011).
"""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
CHECK = RIG / "check-build-stage.py"

BASE = {
    "GRBM_STATUS": 0x00000000, "CP_STAT": 0x00000000, "CP_STALLED_STAT1": 0,
    "CP_STALLED_STAT2": 0, "CP_STALLED_STAT3": 0, "CP_ME_CNTL": 0, "CP_MEC_CNTL": 0,
    "RLC_CNTL": 1, "CP_RB0_BASE": 0xFF002190, "CP_RB0_CNTL": 0x90A,
    "CP_RB0_WPTR": 0x500, "CP_RB0_RPTR": 0x500, "CP_PFP_UCODE_ADDR": 0,
    "CP_ME_RAM_WADDR": 0, "VM_CONTEXT0_CNTL": 1, "VM_CONTEXT0_PAGE_TABLE_BASE_ADDR": 0xF400A00,
    "VM_CONTEXT0_PAGE_TABLE_START_ADDR": 0xFF00000, "VM_CONTEXT0_PAGE_TABLE_END_ADDR": 0xFF3FFFF,
    "VM_CONTEXT1_PROTECTION_FAULT_STATUS": 0, "VM_0x14D8": 0, "MC_VM_FB_LOCATION": 0xF4FFF400,
}
WEDGE = {"GRBM_STATUS": 0xA0003028, "CP_STAT": 0x84008000,
         "CP_STALLED_STAT2": 0x100, "CP_STALLED_STAT3": 0x400}
STALLED = {"GRBM_STATUS": 0xA0003028, "CP_STAT": 0x94008200, "CP_RB0_RPTR": 0}


def evidence(tmp_path, name, regs, digest="ab" * 32):
    lines = []
    for _ in range(2):
        lines.append("sample")
        for reg, value in {**BASE, **regs}.items():
            lines.append("reg %s 0x0000 0x%08X" % (reg, value))
    lines.append("guest /sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled")
    lines.append("guest dmesg amdgpu: ring gfx test failed (-110)")
    lines.append("glkvm WebRTC(FEC) H.264 | video 1280x1024 readyState 4")
    if digest:
        lines.append("qemu-sha256 " + digest)
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n")
    return path


def run(*files):
    return subprocess.run([sys.executable, str(CHECK)] + [str(f) for f in files],
                          capture_output=True, text=True)


def test_a_shared_stage_is_named_along_with_both_binaries(tmp_path):
    r = run(evidence(tmp_path, "a.txt", STALLED, "ab" * 32),
            evidence(tmp_path, "b.txt", STALLED, "cd" * 32))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "the stage is shared across 2 binaries" in r.stdout
    assert "binary abababab" in r.stdout and "binary cdcdcdcd" in r.stdout


def test_a_differing_stage_is_named(tmp_path):
    r = run(evidence(tmp_path, "a.txt", STALLED, "ab" * 32),
            evidence(tmp_path, "b.txt", WEDGE, "cd" * 32))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "the stage differs" in r.stdout


def test_a_file_without_its_binary_is_refused(tmp_path):
    r = run(evidence(tmp_path, "a.txt", STALLED), evidence(tmp_path, "b.txt", STALLED, digest=""))
    assert r.returncode == 1
    assert "qemu-sha256" in r.stdout


def test_one_file_compares_nothing(tmp_path):
    r = run(evidence(tmp_path, "a.txt", STALLED))
    assert r.returncode == 2
    assert "usage:" in r.stderr


def test_a_file_the_judge_rejects_is_refused(tmp_path):
    bad = evidence(tmp_path, "bad.txt", STALLED)
    bad.write_text(bad.read_text().replace("CP_RB0_BASE", "SOMETHING_ELSE"))
    r = run(bad, evidence(tmp_path, "b.txt", STALLED, "cd" * 32))
    assert r.returncode == 1
    assert "the judge rejects it" in r.stdout
