"""check-linux-reference.py on synthetic evidence: the three outcomes and the expect gate.

The fixtures are written here and stand in for no hardware run; they pin the judge's definitions,
including the stalled class the tactical build's parity boot produced (plan/0010#build-parity).
"""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
JUDGE = RIG / "check-linux-reference.py"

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


def run(tmp_path, regs, expect="any", failure=True, digest=True, trace=True, dmar=False):
    ev = tmp_path / "evidence.txt"
    lines = []
    for _ in range(2):
        lines.append("sample")
        for name, value in regs.items():
            lines.append("reg %s 0x0000 0x%08X" % (name, value))
    lines.append("guest /sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled")
    lines.append("guest dmesg amdgpu: ring gfx test failed (-110)" if failure else "")
    lines.append("glkvm WebRTC(FEC) H.264 | video 1280x1024 readyState 4")
    if digest:
        lines.append("qemu-sha256 " + "ab" * 32)
    if trace:
        lines.append("trace vfio_pci_reset_rung 0000:02:00.0 bus")
    lines.append("journal Nov 30 10:00:00 rope kernel: vfio-pci 0000:02:00.0: resetting")
    if dmar:
        lines.append("journal Nov 30 10:00:01 rope kernel: DMAR: [DMA Read NO_PASID] Request device [0000:02:00.0] fault addr 0x1 [fault reason 0x0c]")
    ev.write_text("\n".join(lines) + "\n")
    return subprocess.run([sys.executable, str(JUDGE), str(ev), "--expect", expect],
                          capture_output=True, text=True)


def regs(**over):
    out = dict(BASE)
    out.update(over)
    return out


def test_working_needs_no_failure_line(tmp_path):
    r = run(tmp_path, regs(), failure=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: working" in r.stdout


def test_wedge_is_the_retired_ring_with_the_lost_write(tmp_path):
    r = run(tmp_path, regs(**WEDGE))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: wedge reproduced" in r.stdout


def test_stalled_is_the_unretired_ring(tmp_path):
    r = run(tmp_path, regs(**STALLED))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: stalled" in r.stdout
    assert "WPTR 0x500 RPTR 0x0 CP_STAT 0x94008200" in r.stdout


def test_not_working_accepts_both_failure_classes(tmp_path):
    assert run(tmp_path, regs(**WEDGE), "not-working").returncode == 0
    assert run(tmp_path, regs(**STALLED), "not-working").returncode == 0
    assert run(tmp_path, regs(), "not-working", failure=False).returncode == 1


def test_an_expectation_of_working_fails_on_stalled(tmp_path):
    r = run(tmp_path, regs(**STALLED), "working")
    assert r.returncode == 1
    assert "the outcome is stalled" in r.stdout


def test_inconsistent_evidence_still_fails(tmp_path):
    # Busy with no failure line names no outcome.
    r = run(tmp_path, regs(**WEDGE), failure=False)
    assert r.returncode == 1
    assert "FAIL" in r.stdout


def test_a_working_outcome_needs_the_binary_digest(tmp_path):
    r = run(tmp_path, regs(), failure=False, digest=False)
    assert r.returncode == 1
    assert "needs the binary's digest" in r.stdout


def test_a_working_outcome_needs_a_clean_host_iommu_log(tmp_path):
    r = run(tmp_path, regs(), failure=False, dmar=True)
    assert r.returncode == 1
    assert "needs a clean host IOMMU log" in r.stdout


def test_a_working_outcome_needs_the_reset_trace(tmp_path):
    r = run(tmp_path, regs(), failure=False, trace=False)
    assert r.returncode == 1
    assert "needs the reset-path trace" in r.stdout
