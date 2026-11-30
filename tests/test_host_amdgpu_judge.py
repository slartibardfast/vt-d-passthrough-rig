"""check-host-amdgpu.py on synthetic transcripts: the host control names one outcome.

The fixtures are written here and stand in for no hardware run. They pin what the one controlled
amdgpu boot must show before it counts (plan/0011#establish-the-host-amdgpu-control, call/0025).
"""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
CHECK = RIG / "check-host-amdgpu.py"

HEAD = """=== host amdgpu control ===
driver before: vfio-pci
iommu group: 17
amdgpu loaded with cik_support=1
cik_support now: 1
driver now: amdgpu
"""
ORDER = """journal amdgpu 0000:02:00.0: detected ip block number 0 <common_v1_0_0> (cik_common)
journal amdgpu 0000:02:00.0: detected ip block number 1 <gmc_v7_0_0> (gmc_v7_0)
journal amdgpu 0000:02:00.0: detected ip block number 2 <ih_v2_0_0> (cik_ih)
journal amdgpu 0000:02:00.0: detected ip block number 3 <gfx_v7_3_0> (gfx_v7_0)
journal amdgpu 0000:02:00.0: detected ip block number 4 <sdma_v2_0_0> (cik_sdma)
journal amdgpu 0000:02:00.0: detected ip block number 5 <smu_v1_0_0> (powerplay)
"""
FAILED = "journal amdgpu 0000:02:00.0: [drm:amdgpu_ring_test_helper [amdgpu]] *ERROR* ring gfx test failed (-110)"
HWI = "journal amdgpu 0000:02:00.0: hw_init of IP block <gfx_v7_0> failed -110"
WORKING = "journal amdgpu 0000:02:00.0: [drm] Initialized amdgpu 3.64.0 for 0000:02:00.0 on minor 0"
SMC = "smc clk=0x1 pc=0x0 flags=0x0 running=0"
RESTORE = "restore: reboot owed"


def evidence(tmp_path, parts, name="evidence.txt"):
    path = tmp_path / name
    path.write_text("\n".join(parts) + "\n")
    return path


def run(path):
    return subprocess.run([sys.executable, str(CHECK), str(path)], capture_output=True, text=True)


def test_a_failed_host_init_is_named(tmp_path):
    r = run(evidence(tmp_path, [HEAD, ORDER, FAILED, HWI, SMC, RESTORE]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ring test before the SMC block: gfx at 3, smu at 5" in r.stdout
    assert "outcome: failed" in r.stdout


def test_a_probe_that_fails_during_load_is_named(tmp_path):
    probe = "journal amdgpu 0000:02:00.0: initializing kernel modesetting (HAWAII 0x1002:0x67B0 0x174B:0xE285 0x00)."
    probe_failed = "journal amdgpu 0000:02:00.0: probe with driver amdgpu failed with error -110"
    head = HEAD.replace("driver now: amdgpu\n", "driver now: \n")
    r = run(evidence(tmp_path, [head, probe, ORDER, FAILED, probe_failed, SMC, RESTORE]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: failed" in r.stdout


def test_a_working_host_init_is_named(tmp_path):
    r = run(evidence(tmp_path, [HEAD, ORDER, WORKING, RESTORE]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: working" in r.stdout


def test_a_missing_reboot_restore_fails(tmp_path):
    r = run(evidence(tmp_path, [HEAD, ORDER, FAILED, SMC]))
    assert r.returncode == 1
    assert "reboot restore" in r.stdout


def test_a_wrong_block_order_fails(tmp_path):
    swapped = ORDER.replace("number 3 <gfx_v7_3_0>", "number 5 <gfx_v7_3_0>").replace(
        "number 5 <smu_v1_0_0>", "number 3 <smu_v1_0_0>")
    r = run(evidence(tmp_path, [HEAD, swapped, FAILED, RESTORE]))
    assert r.returncode == 1
    assert "does not precede" in r.stdout


def test_a_journal_with_no_outcome_fails(tmp_path):
    r = run(evidence(tmp_path, [HEAD, ORDER, SMC, RESTORE]))
    assert r.returncode == 1
    assert "names neither" in r.stdout
