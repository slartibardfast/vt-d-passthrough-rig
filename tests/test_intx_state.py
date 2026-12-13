"""The interrupt-state witness reads the real config space and the host's INTx count."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "intx-state.py"


def fake_device(tmp_path, command=0x0406, status=0x0018, msi_ctl=0x0001):
    b = bytearray(256)
    b[0x00], b[0x01] = 0x02, 0x00
    b[0x02], b[0x03] = 0x67, 0xB0
    b[0x04], b[0x05] = command & 0xFF, command >> 8
    b[0x06], b[0x07] = status & 0xFF, status >> 8
    b[0x34] = 0x40
    b[0x40] = 0x05
    b[0x42], b[0x43] = msi_ctl & 0xFF, msi_ctl >> 8
    dev = tmp_path / "sys" / "bus" / "pci" / "devices" / "0000:02:00.0"
    dev.mkdir(parents=True)
    (dev / "config").write_bytes(bytes(b))
    return tmp_path / "sys"


def run(root, interrupts):
    out = subprocess.run([sys.executable, str(SCRIPT), "--sysfs-root", str(root),
                          "--interrupts", str(interrupts), "--label", "test"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_config_bits_and_the_intx_count(tmp_path):
    root = fake_device(tmp_path)
    irq = tmp_path / "interrupts"
    irq.write_text("           CPU0       CPU1\n"
                   " 45:         10          2   PCI-MSI  vfio-intx(0000:02:00.0)\n")
    d = run(root, irq)
    assert d["config"]["present"] is True
    assert d["config"]["intx_disable"] is True
    assert d["config"]["interrupt_status"] is True
    assert d["config"]["msi"]["enable"] is True
    assert d["intx"]["count"] == 12


def test_a_clear_command_and_a_disabled_msi(tmp_path):
    root = fake_device(tmp_path, command=0x0006, status=0x0010, msi_ctl=0x0000)
    irq = tmp_path / "interrupts"
    irq.write_text("           CPU0\n")
    d = run(root, irq)
    assert d["config"]["intx_disable"] is False
    assert d["config"]["interrupt_status"] is False
    assert d["config"]["msi"]["enable"] is False
    assert d["intx"]["present"] is False
    assert d["intx"]["count"] == 0


def test_a_missing_config_names_the_reason(tmp_path):
    root = tmp_path / "sys"
    root.mkdir()
    irq = tmp_path / "interrupts"
    irq.write_text("")
    d = run(root, irq)
    assert d["config"]["present"] is False
    assert d["config"]["reason"]


def test_count_only_skips_the_config_read(tmp_path):
    root = fake_device(tmp_path)
    irq = tmp_path / "interrupts"
    irq.write_text(" 45:         7          0   PCI-MSI  vfio-intx(0000:02:00.0)\n")
    out = subprocess.run([sys.executable, str(SCRIPT), "--sysfs-root", str(root),
                          "--interrupts", str(irq), "--count-only"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    d = json.loads(out.stdout)
    assert d["config"]["skipped"] == "count-only"
    assert d["intx"]["count"] == 7


def test_the_pm_and_pcie_words(tmp_path):
    b = bytearray(256)
    b[0x04], b[0x05] = 0x06, 0x00
    b[0x06], b[0x07] = 0x10, 0x00
    b[0x34] = 0x40
    b[0x40] = 0x01          # PM capability
    b[0x41] = 0x50
    b[0x44], b[0x45] = 0x03, 0x00   # PMCSR: D3hot
    b[0x50] = 0x10          # PCIe capability
    b[0x51] = 0x00
    b[0x58], b[0x59] = 0x07, 0x00   # DevCtl
    b[0x60], b[0x61] = 0x08, 0x00   # LnkCtl
    b[0x62], b[0x63] = 0x11, 0x00   # LnkSta
    dev = tmp_path / "sys/bus/pci/devices/0000:02:00.0"
    dev.mkdir(parents=True)
    (dev / "config").write_bytes(bytes(b))
    irq = tmp_path / "interrupts"
    irq.write_text("")
    out = subprocess.run([sys.executable, str(SCRIPT), "--sysfs-root", str(tmp_path / "sys"),
                          "--interrupts", str(irq)], capture_output=True, text=True)
    d = json.loads(out.stdout)
    assert d["config"]["pm"]["power_state"] == 3
    assert d["config"]["pm"]["pmcsr"] == "0x0003"
    assert d["config"]["pcie"]["devctl"] == "0x0007"
    assert d["config"]["pcie"]["lnkctl"] == "0x0008"
    assert d["config"]["pcie"]["lnksta"] == "0x0011"
