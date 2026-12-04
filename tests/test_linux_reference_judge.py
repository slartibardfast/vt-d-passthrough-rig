"""check-linux-reference.py on synthetic evidence: the four outcomes and the expect gate.

The fixtures are written here and stand in for no hardware run; they pin the judge's definitions,
including the stalled class the tactical build's parity boot produced (plan/0010#build-parity)
and the two init-failure classes of 2026-12-03 and 2026-12-04, whose lines are the session's
own, verbatim.
"""
import subprocess
import sys
from pathlib import Path

import pytest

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

LIVE = "WebRTC(FEC) H.264 | video 1280x1024 readyState 4"
NO_SIGNAL = ("V1.10.1 release3 (RM1) No HDMI signal detected The remote device may be in sleep "
             "mode.")

# The twelve boots of session 3 that failed their init, verbatim from their reports: the
# ring-test line's time and ring, the block's hw_init line's time and block, the class the
# judge names, and the fatal line's time. Seven are sdma and five are compute.
INIT_FAILURES = [
    ("7.503421", "sdma0", "7.503904", "cik_sdma", "sdma", "7.503909"),
    ("6.406310", "sdma1", "6.406754", "cik_sdma", "sdma", "6.406759"),
    ("7.405514", "sdma1", "7.406112", "cik_sdma", "sdma", "7.406118"),
    ("6.511211", "sdma0", "6.511786", "cik_sdma", "sdma", "6.511792"),
    ("6.622292", "sdma0", "6.622773", "cik_sdma", "sdma", "6.622778"),
    ("6.415439", "sdma0", "6.416024", "cik_sdma", "sdma", "6.416029"),
    ("6.448668", "sdma0", "6.449250", "cik_sdma", "sdma", "6.449255"),
    ("6.635241", "comp_1.0.1", "6.635946", "gfx_v7_0", "compute", "6.635962"),
    ("6.828619", "comp_1.0.1", "6.829378", "gfx_v7_0", "compute", "6.829384"),
    ("6.633276", "comp_1.0.1", "6.633887", "gfx_v7_0", "compute", "6.633893"),
    ("6.753185", "comp_1.0.0", "6.754024", "gfx_v7_0", "compute", "6.754029"),
    ("6.623440", "comp_1.0.1", "6.624189", "gfx_v7_0", "compute", "6.624194"),
]


def init_lines(row):
    ring_at, ring, block_at, block, _, fatal_at = row
    return [
        "[%12s] amdgpu 0000:00:04.0: [drm:amdgpu_ring_test_helper [amdgpu]] *ERROR* ring %s test failed (-110)"
        % (ring_at, ring),
        "[%12s] amdgpu 0000:00:04.0: hw_init of IP block <%s> failed -110" % (block_at, block),
        "[%12s] amdgpu 0000:00:04.0: Fatal error during GPU init" % fatal_at,
    ]


def run(tmp_path, regs, expect="any", failure=True, digest=True, trace=True, dmar=False,
        glkvm=LIVE, connector=True):
    """`failure` is True for the GFX ring line of the THP-era wedge, False for no failure
    line, and a list of kernel-log lines otherwise. `glkvm` is the text that follows
    `glkvm `, or None for no observation at all."""
    ev = tmp_path / "evidence.txt"
    lines = []
    for _ in range(2):
        lines.append("sample")
        for name, value in regs.items():
            lines.append("reg %s 0x0000 0x%08X" % (name, value))
    if connector:
        lines.append("guest /sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled")
    if failure is True:
        lines.append("guest dmesg amdgpu: ring gfx test failed (-110)")
    elif failure:
        lines += ["guest dmesg " + line for line in failure]
    if glkvm is not None:
        lines.append("glkvm " + glkvm)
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


def test_not_working_accepts_every_failure_class(tmp_path):
    assert run(tmp_path, regs(**WEDGE), "not-working").returncode == 0
    assert run(tmp_path, regs(**STALLED), "not-working").returncode == 0
    assert run(tmp_path, regs(), "not-working", failure=init_lines(INIT_FAILURES[0])).returncode == 0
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


@pytest.mark.parametrize("row", INIT_FAILURES)
def test_each_session3_init_failure_is_named_with_its_class_and_stage(tmp_path, row):
    # The rebar capture's shape: armed, not busy, no fault, no connector, no observation.
    r = run(tmp_path, regs(), failure=init_lines(row), glkvm="no observation", connector=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: init failed: %s (-110) at %.3f s." % (row[4], float(row[2])) in r.stdout
    assert "outcome class: failure" in r.stdout


def test_the_ring_line_is_optional_for_an_init_failure(tmp_path):
    r = run(tmp_path, regs(), failure=init_lines(INIT_FAILURES[6])[1:], glkvm="no observation")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: init failed: sdma (-110) at 6.449 s." in r.stdout


def test_an_init_failure_needs_the_fatal_line(tmp_path):
    r = run(tmp_path, regs(), failure=init_lines(INIT_FAILURES[6])[:2])
    assert r.returncode == 1
    assert "not self-consistent" in r.stdout


def test_a_wedge_signature_over_an_sdma_line_names_the_log_class(tmp_path):
    r = run(tmp_path, regs(**WEDGE), failure=init_lines(INIT_FAILURES[6]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: init failed: sdma" in r.stdout
    assert "wedge reproduced" not in r.stdout


def test_a_wedge_signature_over_a_compute_line_is_still_the_wedge(tmp_path):
    # The THP-era wedge and the compute class share the gfx_v7_0 init line: the samples keep
    # them apart.
    r = run(tmp_path, regs(**WEDGE), failure=init_lines(INIT_FAILURES[7]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: wedge reproduced" in r.stdout


def test_a_named_failure_needs_no_glkvm_observation(tmp_path):
    for failure_regs in (regs(**WEDGE), regs(**STALLED)):
        for observation in (NO_SIGNAL, None):
            r = run(tmp_path, failure_regs, glkvm=observation)
            assert r.returncode == 0, r.stdout + r.stderr
            assert "outcome class: failure" in r.stdout


def test_a_working_outcome_needs_the_glkvm_observation(tmp_path):
    for observation in (NO_SIGNAL, None):
        r = run(tmp_path, regs(), failure=False, glkvm=observation)
        assert r.returncode == 1
        assert "GLKVM observation" in r.stdout


def test_a_working_outcome_needs_a_connector_and_the_check_can_fire(tmp_path):
    r = run(tmp_path, regs(), failure=False, connector=False)
    assert r.returncode == 1
    assert "must report a connector connected and enabled" in r.stdout


def test_only_working_prints_the_pass_class(tmp_path):
    assert "outcome class: pass" in run(tmp_path, regs(), failure=False).stdout
    assert "outcome class: pass" not in run(tmp_path, regs(**WEDGE)).stdout
    assert "outcome class: pass" not in run(tmp_path, regs(**STALLED)).stdout


def test_an_expectation_of_working_fails_on_an_init_failure(tmp_path):
    r = run(tmp_path, regs(), "working", failure=init_lines(INIT_FAILURES[6]))
    assert r.returncode == 1
    assert "the outcome is init failed: sdma" in r.stdout
