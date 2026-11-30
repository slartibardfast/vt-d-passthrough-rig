"""check-amdgpu-init-map.py on synthetic maps: every quote must re-resolve.

The fixtures are written here and stand in for no hardware run. They pin the map's discipline: a
quoted line that its evidence does not carry fails, a missing point fails, and the first divergence
must be the ring test (plan/0011#map-the-amdgpu-init-on-both-sides).
"""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
CHECK = RIG / "check-amdgpu-init-map.py"

EVIDENCE = {
    "host-amdgpu-control.txt": "journal amdgpu 0000:02:00.0: detected ip block number 3 <gfx_v7_3_0> (gfx_v7_0)\n"
                               "journal amdgpu 0000:02:00.0: Fetched VBIOS from platform\n"
                               "journal amdgpu 0000:02:00.0: ring gfx test failed (-110)\n"
                               "smc clk=0x1 pc=0x0 flags=0x1 running=0\n"
                               "reg CP_PFP_UCODE_ADDR 0xC150 0x000000E5\n"
                               "journal amdgpu 0000:02:00.0: PCIE GART of 1024M enabled (table at 0x000000F400A00000).\n",
    "host-cp-control.txt": "[drm] ib test on ring 1 succeeded in 0 usecs\n"
                           "radeon 0000:02:00.0: [drm] Initialized radeon 2.51.0 for 0000:02:00.0 on minor 2\n",
    "linux-reference-amdgpu-baseline.txt": "guest dmesg amdgpu 0000:00:04.0: detected ip block number 3 <gfx_v7_3_0> (gfx_v7_0)\n"
                                           "guest dmesg amdgpu 0000:00:04.0: Fetched VBIOS from ROM BAR\n"
                                           "guest dmesg amdgpu 0000:00:04.0: ring gfx test failed (-110)\n"
                                           "trace vfio_quirk_ati_bonaire_smc_probe 0000:02:00.0 clk=0x1 pc=0x0\n"
                                           "guest dmesg amdgpu 0000:00:04.0: PCIE GART of 1024M enabled (table at 0x000000F400A00000).\n"
                                           "reg CP_PFP_UCODE_ADDR 0xC150 0x000000E5\n",
}

GOOD = """point block-order
host-amdgpu detected ip block number 3 <gfx_v7_3_0> (gfx_v7_0)
host-radeon not-recorded
guest detected ip block number 3 <gfx_v7_3_0> (gfx_v7_0)
verdict same

point vbios-read
host-amdgpu Fetched VBIOS from platform
host-radeon not-recorded
guest Fetched VBIOS from ROM BAR
verdict differs

point gart
host-amdgpu PCIE GART of 1024M enabled
host-radeon not-recorded
guest PCIE GART of 1024M enabled
verdict same

point ucode-version
host-amdgpu reg CP_PFP_UCODE_ADDR 0xC150 0x000000E5
host-radeon not-recorded
guest reg CP_PFP_UCODE_ADDR 0xC150 0x000000E5
verdict same

point ring-test
host-amdgpu ring gfx test failed (-110)
host-radeon ib test on ring 1 succeeded in 0 usecs
guest ring gfx test failed (-110)
verdict differs

point smc-state
host-amdgpu smc clk=0x1 pc=0x0
host-radeon not-recorded
guest smc_probe 0000:02:00.0 clk=0x1 pc=0x0
verdict same

first-divergence ring-test: radeon's IB tests pass on the host; amdgpu's GFX ring test times out on the host and in the guest
"""


def setup(tmp_path):
    evidence = tmp_path / "work/evidence"
    evidence.mkdir(parents=True)
    for name, text in EVIDENCE.items():
        (evidence / name).write_text(text)
    map_path = tmp_path / "map.txt"
    map_path.write_text(GOOD)
    return map_path


def run(map_path, root):
    return subprocess.run([sys.executable, str(CHECK), str(map_path), "--root", str(root)],
                          capture_output=True, text=True)


def test_a_resolving_map_passes(tmp_path):
    r = run(setup(tmp_path), tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "first divergence: ring-test" in r.stdout
    assert "ok: the map quotes" in r.stdout


def test_a_quote_the_evidence_lacks_fails(tmp_path):
    map_path = setup(tmp_path)
    map_path.write_text(map_path.read_text().replace("PCIE GART of 1024M enabled\nhost-radeon", "PCIE GART of 2048M enabled\nhost-radeon", 1))
    r = run(map_path, tmp_path)
    assert r.returncode == 1
    assert "does not carry" in r.stdout


def test_a_missing_point_fails(tmp_path):
    map_path = setup(tmp_path)
    map_path.write_text(map_path.read_text().replace("point smc-state", "point smc"))
    r = run(map_path, tmp_path)
    assert r.returncode == 1
    assert "no smc-state point" in r.stdout


def test_a_wrong_first_divergence_fails(tmp_path):
    map_path = setup(tmp_path)
    map_path.write_text(map_path.read_text().replace("first-divergence ring-test:", "first-divergence vbios-read:"))
    r = run(map_path, tmp_path)
    assert r.returncode == 1
    assert "must start with the ring-test point" in r.stdout


def test_usage_without_a_map(tmp_path):
    r = subprocess.run([sys.executable, str(CHECK)], capture_output=True, text=True)
    assert r.returncode == 2
    assert "usage:" in r.stderr
