"""check-iommu-faults.py on synthetic evidence: each verdict and each refusal.

These fixtures are written here, not captured; they test the judge's rules and stand in for no
hardware run (plan/0010#iommu-fault-decode).
"""
import subprocess
import sys
import struct
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
JUDGE = RIG / "check-iommu-faults.py"

# GPU page 0xFF00200 shifted left by twelve, a 16 KiB ring.
RING = "target ring0 gpu=0xFF00200000 size=0x4000\n"
IH_WPTR = "target ih_wptr_writeback gpu=0xFF01000000 size=0x4\n"
# One 4 KiB system page per GART entry: entry page 0xFF00200 holds system page 0x81d8000.
GART = ("gart 0xff00200 00000000 081d8003\ngart 0xff01000 00000000 0aff8003\n"
        "gart 0xff00300 00000000 07398003\n")


def run(tmp_path, body):
    ev = tmp_path / "evidence.txt"
    ev.write_text(body)
    return subprocess.run([sys.executable, str(JUDGE), str(ev)], capture_output=True, text=True)


def journal(addr, direction="Write", reason="0x0c"):
    return ("journal Nov 30 10:21:44 rope kernel: DMAR: [DMA %s NO_PASID] Request device "
            "[0000:02:00.0] fault addr 0x%x [fault reason %s] non-zero reserved fields in PTE\n"
            % (direction, addr, reason))


def test_every_fault_owned_is_named(tmp_path):
    r = run(tmp_path, "run x driver amdgpu\n" + RING + IH_WPTR + GART + journal(0x81D8000)
            + journal(0xAFF8120, "Read") + journal(0x7398000, "Read"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: named. 3 fault(s): 3 mapped, 0 unmapped." in r.stdout
    assert "fault Write 0x081D8000 reason 0x0C: ring0 (gpu page 0xFF00200, inline)" in r.stdout
    assert "fault Read  0x0AFF8120 reason 0x0C: ih_wptr_writeback (gpu page 0xFF01000, inline)" in r.stdout
    assert "fault Read  0x07398000 reason 0x0C: gtt entry, no named target (gpu page 0xFF00300, inline)" in r.stdout


def test_a_fault_on_an_unmapped_page_is_declared_and_still_exits_zero(tmp_path):
    r = run(tmp_path, "run x driver amdgpu\n" + RING + GART + journal(0x8480000))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: declared. 1 fault(s): 0 mapped, 1 unmapped." in r.stdout
    assert "UNMAPPED, no sample names this system page" in r.stdout


def test_a_boot_without_faults_is_named(tmp_path):
    r = run(tmp_path, "run x driver amdgpu\n" + RING + GART + "journal Nov 30 10:21:39 rope kernel: vfio-pci 0000:02:00.0: resetting\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: named. This boot logged no IOMMU fault for the device." in r.stdout


@pytest.mark.parametrize("missing", ["journal", "gart"])
def test_missing_evidence_fails_instead_of_judging(tmp_path, missing):
    body = "run x driver amdgpu\n" + RING + GART + journal(0x81D8000)
    if missing == "journal":
        body = "run x driver amdgpu\n" + RING + GART
    else:
        body = "run x driver amdgpu\n" + RING + journal(0x81D8000)
    r = run(tmp_path, body)
    assert r.returncode == 1, r.stdout + r.stderr
    expected = "no journal window" if missing == "journal" else "no sample carries a readable GART table"
    assert "FAIL %s" % expected in r.stdout


def test_a_probe_snapshot_file_names_a_fault(tmp_path):
    """The pre-teardown samples are files: a read-hw-state.py transcript and a pmemsave dump. The dump
    is indexed from the transcript's page-table start register."""
    txt = tmp_path / "probe-1.txt"
    binp = tmp_path / "probe-1.gart.bin"
    txt.write_text("reg VM_CONTEXT0_PAGE_TABLE_START_ADDR 0x155C 0x0FF00000\n"
                   "reg VM_CONTEXT0_PAGE_TABLE_END_ADDR 0x157C 0x0FF3FFFF\n"
                   "target ring0 gpu=0xFF00200000 size=0x4000\n")
    data = bytearray(0x201 * 8)
    struct.pack_into("<II", data, 0x200 * 8, 0x081D8003, 0)      # entry 0x200 maps system page 0x81d8000
    binp.write_bytes(bytes(data))
    ev = tmp_path / "evidence.txt"
    ev.write_text("run x driver amdgpu\nsnapshot 1 %s %s\n%s" % (txt, binp, journal(0x81D8000)))
    r = subprocess.run([sys.executable, str(JUDGE), str(ev)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "sample snapshot 1 targets 1, GART entries 1" in r.stdout
    assert "ring0 (gpu page 0xFF00200, snapshot 1)" in r.stdout


def test_a_single_transcript_sample_is_a_table(tmp_path):
    """`sample NAME TXT` takes both the targets and the entries from one read-hw-state transcript."""
    txt = tmp_path / "probe-frozen.txt"
    txt.write_text("frozen 0x1410 0x00000001\n" + RING + GART)
    ev = tmp_path / "evidence.txt"
    ev.write_text("run x driver amdgpu\nsample frozen %s\n%s" % (txt, journal(0x81D8000)))
    r = subprocess.run([sys.executable, str(JUDGE), str(ev)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ring0 (gpu page 0xFF00200, frozen)" in r.stdout


def test_uppercase_hex_in_the_table_is_read(tmp_path):
    """read-hw-state.py prints the table words with %08X, so the parser must accept uppercase."""
    body = "run x driver amdgpu\n" + RING + "gart 0xff00200 00000000 081D8003\n" + journal(0x81D8000)
    r = run(tmp_path, body)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ring0 (gpu page 0xFF00200, inline)" in r.stdout


def test_the_hold_dummy_fill_names_nothing_and_is_declared(tmp_path):
    """A dump with no valid entry is a sample, not a failure to judge: the fault is then declared."""
    txt = tmp_path / "hold.txt"
    binp = tmp_path / "hold.gart.bin"
    txt.write_text("reg VM_CONTEXT0_PAGE_TABLE_START_ADDR 0x155C 0x0FF00000\n"
                   "target ring0 gpu=0xFF00200000 size=0x4000\n")
    binp.write_bytes(struct.pack("<II", 0x0AC57000, 0))           # the dummy fill: address, flags 0
    ev = tmp_path / "evidence.txt"
    ev.write_text("run x driver amdgpu\nsnapshot 1 %s %s\n%s" % (txt, binp, journal(0x81D8000)))
    r = subprocess.run([sys.executable, str(JUDGE), str(ev)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: declared. 1 fault(s): 0 mapped, 1 unmapped." in r.stdout


def test_the_match_is_by_page_not_by_address(tmp_path):
    # System page 0x81d8000 is mapped; the neighbouring page 0x81d9000 is not, though its address
    # differs from the mapped one by a single hex digit.
    r = run(tmp_path, "run x driver amdgpu\n" + RING + GART + journal(0x81D9000))
    assert r.returncode == 0
    assert "outcome: declared. 1 fault(s): 0 mapped, 1 unmapped." in r.stdout
