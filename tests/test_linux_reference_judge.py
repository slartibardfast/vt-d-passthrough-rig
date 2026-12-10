"""check-linux-reference.py on synthetic evidence: the four outcomes and the expect gate.

The fixtures are written here and stand in for no hardware run; they pin the judge's definitions,
including the stalled class the tactical build's parity boot produced (plan/0010#build-parity)
and the two init-failure classes of 2026-12-03 and 2026-12-04, whose lines are the session's
own, verbatim.
"""
import json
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
# judge names, and the fatal line's time. The times are kernel timestamps in microseconds
# and are formatted when the lines are built. Seven are sdma and five are compute.
INIT_FAILURES = [
    (7503421, "sdma0", 7503904, "cik_sdma", "sdma", 7503909),
    (6406310, "sdma1", 6406754, "cik_sdma", "sdma", 6406759),
    (7405514, "sdma1", 7406112, "cik_sdma", "sdma", 7406118),
    (6511211, "sdma0", 6511786, "cik_sdma", "sdma", 6511792),
    (6622292, "sdma0", 6622773, "cik_sdma", "sdma", 6622778),
    (6415439, "sdma0", 6416024, "cik_sdma", "sdma", 6416029),
    (6448668, "sdma0", 6449250, "cik_sdma", "sdma", 6449255),
    (6635241, "comp_1.0.1", 6635946, "gfx_v7_0", "compute", 6635962),
    (6828619, "comp_1.0.1", 6829378, "gfx_v7_0", "compute", 6829384),
    (6633276, "comp_1.0.1", 6633887, "gfx_v7_0", "compute", 6633893),
    (6753185, "comp_1.0.0", 6754024, "gfx_v7_0", "compute", 6754029),
    (6623440, "comp_1.0.1", 6624189, "gfx_v7_0", "compute", 6624194),
]


def stamp(usec):
    return "%d.%06d" % divmod(usec, 1000000)


def init_lines(row):
    ring_at, ring, block_at, block, _, fatal_at = row
    return [
        "[%12s] amdgpu 0000:00:04.0: [drm:amdgpu_ring_test_helper [amdgpu]] *ERROR* ring %s test failed (-110)"
        % (stamp(ring_at), ring),
        "[%12s] amdgpu 0000:00:04.0: hw_init of IP block <%s> failed -110" % (stamp(block_at), block),
        "[%12s] amdgpu 0000:00:04.0: Fatal error during GPU init" % stamp(fatal_at),
    ]


def run(tmp_path, regs, expect="any", failure=True, digest=True, trace=True, dmar=False,
        glkvm=LIVE, connector=True, step=None):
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
    argv = [sys.executable, str(JUDGE), str(ev), "--expect", expect]
    if step is not None:
        log = tmp_path / "pre-start-reset.jsonl"
        log.write_text("".join(json.dumps(entry, sort_keys=True) + "\n" for entry in step))
        argv += ["--step-log", str(log), "--step-line", str(len(step))]
    return subprocess.run(argv, capture_output=True, text=True)


def step_line(branch="reset", **over):
    """One launcher step log line, in the shape the step writes (call/0037)."""
    actions = {"reset": [{"cmd": "snap --mark", "exit": 0},
                         {"cmd": "reset --scope gfx --regs regs-hawaii.json", "exit": 0},
                         {"cmd": "unmark", "exit": 0}],
               "release-reset": [{"cmd": "snap --mark", "exit": 0},
                                 {"cmd": "smc-start", "exit": 0},
                                 {"cmd": "reset --scope gfx --regs regs-hawaii.json", "exit": 0},
                                 {"cmd": "unmark", "exit": 0}],
               "s3": [{"cmd": "probe", "exit": 0}, {"cmd": "rtcwake -m mem -s 20", "exit": 0},
                      {"cmd": "probe", "exit": 0}],
               "boot": [{"cmd": "probe", "exit": 0}],
               "baco": [{"cmd": "probe", "exit": 0}, {"cmd": "baco --baco-action cycle", "exit": 0}],
               "dead-card": [{"cmd": "probe", "exit": 3}]}[branch]
    line = {"branch": branch, "actions": actions, "scope_at_write": "gfx" if actions and
            any(a["cmd"].startswith("reset ") for a in actions) else None,
            "before": {"posted": branch == "reset" or branch == "release-reset" or branch == "s3"}}
    for a in actions:
        if a["cmd"].startswith("reset "):
            line["scope_at_write"] = "gfx"
    line.update(over)
    return line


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


def test_a_working_outcome_with_neither_witness_is_refused_and_told_both_routes(tmp_path):
    r = run(tmp_path, regs(), failure=False, trace=False)
    assert r.returncode == 1
    assert "reset_rung" in r.stdout and "--step-log" in r.stdout


def test_the_step_log_witness_carries_a_working_outcome_when_the_trace_lacks_it(tmp_path):
    """call/0037: the distro QEMU emits no reset_rung, so the launcher's line is the witness."""
    for branch in ("reset", "release-reset"):
        r = run(tmp_path, regs(), failure=False, trace=False, step=[step_line(branch)])
        assert r.returncode == 0, (branch, r.stdout + r.stderr)
        assert "outcome class: pass" in r.stdout
        assert "branch %s" % branch in r.stdout


def test_the_suspend_and_direct_boot_branches_are_witnesses_of_their_own_kind(tmp_path):
    r = run(tmp_path, regs(), failure=False, trace=False, step=[step_line("s3")])
    assert r.returncode == 0, r.stdout + r.stderr
    r = run(tmp_path, regs(), failure=False, trace=False,
            step=[step_line("boot", before={"posted": False})])
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_rekeyed_direct_boot_line_is_a_witness_on_the_cik_predicate(tmp_path):
    """The post-BACO bytes read `posted` true on the kept CONFIG_MEMSIZE while
    asic_init_complete is false, and the gate's direct-boot branch is the one the
    re-key made for them (baco-superset-20261210.md). The judge must accept the
    line the gate itself writes, or lane O's judged boot has no witness."""
    r = run(tmp_path, regs(), failure=False, trace=False,
            step=[step_line("boot", before={"posted": True, "asic_init_complete": False})])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "branch boot" in r.stdout, r.stdout


def test_a_baco_step_line_is_a_witness_when_its_verify_passed(tmp_path):
    """The universal step's branch is the cycle itself (baco-universal-20261210.md), and its
    own verify is the witness the judge reads: a post-BACO boot under OVMF has no reset_rung
    trace of its own when the quirk skips, so the step line is the reset-path evidence."""
    r = run(tmp_path, regs(), failure=False, trace=False,
            step=[step_line("baco", baco={"verify": {"ok": True}})])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "branch baco" in r.stdout, r.stdout


def test_a_baco_step_line_whose_verify_failed_is_not_a_witness(tmp_path):
    r = run(tmp_path, regs(), failure=False, trace=False,
            step=[step_line("baco", baco={"verify": {"ok": False}})])
    assert r.returncode == 1, r.stdout
    assert "verify did not pass" in r.stdout, r.stdout


def test_a_rekeyed_line_whose_cik_witness_reads_posted_stays_refused(tmp_path):
    r = run(tmp_path, regs(), failure=False, trace=False,
            step=[step_line("boot", before={"posted": False, "asic_init_complete": True})])
    assert r.returncode == 1, r.stdout
    assert "asic_init_complete=True" in r.stdout, r.stdout


@pytest.mark.parametrize("branch,over,why", [
    ("reset", {"actions": [{"cmd": "probe", "exit": 0}]}, "names no config write"),
    ("release-reset", {"actions": [{"cmd": "reset --scope gfx", "exit": 0}]}, "claims a release"),
    ("boot", {"before": {"posted": True}}, "the card read posted"),
    ("boot", {"actions": [{"cmd": "probe", "exit": 0}, {"cmd": "reset --scope gfx", "exit": 0}]},
     "records an action"),
    ("reset", {"scope_at_write": "full"}, "does not call acting"),
    ("dead-card", {}, "refused the boot"),
])
def test_a_step_line_that_contradicts_itself_is_not_a_witness(tmp_path, branch, over, why):
    r = run(tmp_path, regs(), failure=False, trace=False, step=[step_line(branch, **over)])
    assert r.returncode == 1, r.stdout
    assert why in r.stdout, r.stdout


def test_a_step_line_beyond_the_log_is_refused_naming_the_log_and_the_position(tmp_path):
    """A capture that counted wrong must be refused by name, not passed on a neighbouring line.

    The case is a launch whose step line never appeared: the log holds fewer lines than the position the
    capture asked for.
    """
    run(tmp_path, regs(), failure=False, trace=False, step=[step_line("reset")])
    log = tmp_path / "pre-start-reset.jsonl"
    r = subprocess.run([sys.executable, str(JUDGE), str(tmp_path / "evidence.txt"), "--expect", "working",
                        "--step-log", str(log), "--step-line", "7"], capture_output=True, text=True)
    assert r.returncode == 1, r.stdout
    assert "holds 1 line(s)" in r.stdout and "line 7" in r.stdout, r.stdout


@pytest.mark.parametrize("row", INIT_FAILURES)
def test_each_session3_init_failure_is_named_with_its_class_and_stage(tmp_path, row):
    # The rebar capture's shape: armed, not busy, no fault, no connector, no observation.
    r = run(tmp_path, regs(), failure=init_lines(row), glkvm="no observation", connector=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: init failed: %s (-110) at %.3f s." % (row[4], row[2] / 1e6) in r.stdout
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
