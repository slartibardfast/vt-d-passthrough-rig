"""The Linux reference launcher's guest topologies, read from its own dry run.

The 290X is a PCIe endpoint behind the host's own root port, and that port stays on the host. The
launcher's --root-port shapes give the card the PCIe path the Linux guest reports used (plan/0011),
and its dry run prints the exact arguments QEMU would receive, so each shape is checked from that
command rather than from a reading of the script. The dry run needs the reference's assets (the host
kernel, the built initramfs, the ROM and their manifest), which exist on the build host only;
elsewhere the test says so and steps aside.
"""

import shlex
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "run-linux-reference.sh"
ASSETS = (Path("/boot/vmlinuz-linux-zen"), ROOT / "work/linux-reference/initramfs-radeon.img",
          ROOT / "290x-vbios.rom", ROOT / "work/linux-reference/hawaii_smc.bin")

if not all(p.exists() for p in ASSETS):
    pytest.skip("the reference's assets exist on the build host only", allow_module_level=True)


def _argv(*flags):
    args = ["/bin/bash", str(LAUNCHER), "--dry-run", *flags]
    r = subprocess.run(args, capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [l for l in r.stdout.splitlines() if l.startswith("qemu-argv: ")]
    assert lines, r.stdout
    return shlex.split(lines[0][len("qemu-argv: "):])


def _devices(argv):
    """The -machine value and every -device, as (name, properties)."""
    out = []
    for i, a in enumerate(argv):
        if a == "-machine":
            out.append(("machine", {"": argv[i + 1]}))
        elif a == "-device":
            name, _, props = argv[i + 1].partition(",")
            out.append((name, dict(p.split("=", 1) for p in props.split(",") if p)))
    return out


def _function(devices, host):
    found = [p for name, p in devices if name == "vfio-pci" and p.get("host") == host]
    assert len(found) == 1, found
    return found[0]


BRIDGES = ("pcie-root-port", "pcie-pci-bridge", "x3130-upstream", "xio3130-downstream")


def test_the_default_shape_is_unchanged():
    devices = _devices(_argv())
    assert ("machine", {"": "pc,accel=kvm,hpet=off"}) in devices
    gpu = _function(devices, "02:00.0")
    assert gpu["bus"] == "pci.0" and gpu["addr"] == "0x4"
    assert "romfile" in gpu and "x-vga" in gpu
    assert not [name for name, _ in devices if name in BRIDGES]
    assert not [p for name, p in devices if name == "vfio-pci" and p.get("host") == "02:00.1"]


def test_the_root_port_carries_both_functions_in_one_slot():
    devices = _devices(_argv("--root-port"))
    assert ("machine", {"": "q35,accel=kvm,hpet=off"}) in devices
    port, = [p for name, p in devices if name == "pcie-root-port"]
    assert port["bus"] == "pcie.0"
    gpu, audio = _function(devices, "02:00.0"), _function(devices, "02:00.1")
    assert gpu["bus"] == audio["bus"] == port["id"]
    assert gpu["addr"] == "0x0" and audio["addr"] == "0x0.1"
    assert gpu["multifunction"] == audio["multifunction"] == "on"
    assert gpu["rombar"] == "0"


def test_the_posted_root_port_differs_by_the_rom_only():
    def without_rom(devices):
        skip = ("rombar", "romfile", "x-vga")
        return [(name, {k: v for k, v in p.items() if k not in skip}) for name, p in devices]

    plain, posted = _devices(_argv("--root-port")), _devices(_argv("--root-port-posted"))
    assert without_rom(plain) == without_rom(posted)
    gpu = _function(posted, "02:00.0")
    assert "rombar" not in gpu and gpu["x-vga"] == "on"
    assert gpu["romfile"].endswith("290x-vbios.rom")


def test_the_port_chain_puts_a_switch_in_the_path():
    devices = _devices(_argv("--port-chain"))
    by_id = {p["id"]: p for _, p in devices if "id" in p}
    assert by_id["rp0"]["bus"] == "pcie.0"
    assert by_id["up0"]["bus"] == "rp0" and by_id["dn0"]["bus"] == "up0"
    assert _function(devices, "02:00.0")["bus"] == "dn0"
    assert _function(devices, "02:00.1")["bus"] == "dn0"


def test_the_gpu_only_root_port_leaves_the_audio_function_out():
    # Attaching both functions to one QEMU changes the reset at start, so the port is read on its
    # own with the GPU as the only function.
    devices = _devices(_argv("--root-port", "--gpu-only"))
    gpu = _function(devices, "02:00.0")
    assert gpu["bus"] == "rp0" and gpu["addr"] == "0x0"
    assert not [p for name, p in devices if name == "vfio-pci" and p.get("host") == "02:00.1"]


def test_the_smc_reset_property_is_on_request_only():
    assert "x-radeon-smc-firmware" not in _function(_devices(_argv()), "02:00.0")
    gpu = _function(_devices(_argv("--smc-reset")), "02:00.0")
    assert gpu["x-radeon-smc-firmware"].endswith("hawaii_smc.bin")
    assert "x-radeon-smc-leave-running" not in gpu
    left = _function(_devices(_argv("--smc-reset", "--smc-leave-running")), "02:00.0")
    assert left["x-radeon-smc-leave-running"] == "on"


def test_the_q35_comparison_shape_keeps_the_bridge():
    devices = _devices(_argv("--q35"))
    bridge, = [p for name, p in devices if name == "pcie-pci-bridge"]
    assert bridge["bus"] == "pcie.0"
    assert _function(devices, "02:00.0")["bus"] == bridge["id"]


def test_karg_reaches_the_kernel_append_line():
    """--karg appends to -append so a boot can vary one driver parameter (plan/0011)."""
    joined = " ".join(_argv("--root-port", "--karg", "amdgpu.rebar=0", "--karg", "amdgpu.dpm=0"))
    line = [l for l in joined.splitlines() if "linuxref.driver=" in l][0]
    assert "amdgpu.rebar=0" in line and "amdgpu.dpm=0" in line
