"""read-hw-state.py's GART read and DMA-target derivation on a scripted monitor.

The monitor answers `xp` from a dictionary, so the entry index arithmetic, the valid-system filter
and the target addresses are tested without a card (plan/0010#iommu-fault-decode). The register
values here are written, not captured.
"""
import importlib.util
import re
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("read_hw_state", RIG / "read-hw-state.py")
rhs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rhs)


class FakeMon:
    """Answers `xp /Nwx 0xADDR` from `mem`, eight words to a line as the monitor prints them."""

    def __init__(self, mem):
        self.mem = mem
        self.commands = 0

    def cmd(self, command, ceiling=60):
        m = re.match(r"xp /(\d+)wx 0x([0-9a-f]+)$", command)
        n, addr = int(m.group(1)), int(m.group(2), 16)
        self.commands += 1
        lines = []
        for i in range(0, n, 8):
            words = [self.mem.get(addr + (i + j) * 4, 0) for j in range(min(8, n - i))]
            lines.append("%016x: " % (addr + i * 4) + " ".join("0x%08x" % w for w in words))
        return "\n".join(lines) + "\n(qemu)"


def registers(start, end, base, fb_location=0xF4FFF400):
    """The words gart_dump() reads, keyed by register offset. The default FB location is the value
    the amdgpu runs measured: 4 GiB of VRAM at 0xF400000000."""
    return {0x155C: start, 0x157C: end, 0x153C: base, 0x2024: fb_location}


def test_gart_dump_keeps_valid_system_entries_and_numbers_them_from_start():
    bar0 = 0xE0000000
    table = bar0 + (0x1000 << 12)
    mem = {table + 1 * 8: 0x081D8003, table + 1 * 8 + 4: 0,
           table + 3 * 8: 0x00000001,                     # valid, not system: dropped
           table + 5 * 8: 0x07398007, table + 5 * 8 + 4: 0x00000000,
           table + 6 * 8: 0x00000000, table + 6 * 8 + 4: 0xDEAD0000}  # address bits only: dropped
    out = rhs.gart_dump(FakeMon(mem), registers(0xFF00000, 0xFF00007, 0x1000, 0), bar0)
    assert out == ["gart 0xFF00001 00000000 081D8003", "gart 0xFF00005 00000000 07398007"]


def test_gart_dump_places_the_table_inside_the_fb_window():
    # FB window base comes from MC_VM_FB_LOCATION bits 15:0 in 16 MiB units; the table's GPU address
    # is relative to it, so the BAR 0 offset subtracts the base.
    bar0 = 0xE0000000
    table_gpu = 0xF400000000 + 0x2000000       # 32 MiB into VRAM
    base = table_gpu >> 12
    mem = {bar0 + 0x2000000: 0x081D8003}
    out = rhs.gart_dump(FakeMon(mem), registers(0xFF00000, 0xFF00007, base), bar0)
    assert out == ["gart 0xFF00000 00000000 081D8003"]


def test_gart_dump_refuses_a_table_it_cannot_place():
    assert rhs.gart_dump(FakeMon({}), registers(0xFF00000, 0xFF00007, 0), 0xE0000000) == [
        "gart_table unreadable start=0xFF00000 end=0xFF00007 base=0x0"]
    assert rhs.gart_dump(FakeMon({}), registers(0xFF00010, 0xFF00000, 0x1000), 0xE0000000) == [
        "gart_table unreadable start=0xFF00010 end=0xFF00000 base=0x1000"]


def test_gart_dump_spans_blocks_and_reports_a_short_read():
    bar0 = 0xE0000000
    table = bar0 + (0x1000 << 12)
    mem = {}
    for e in range(0, 2048, 512):              # one valid entry at the start of every block
        mem[table + e * 8] = 0x081D8003
    mon = FakeMon(mem)
    out = rhs.gart_dump(mon, registers(0xFF00000, 0xFF007FF, 0x1000, 0), bar0)
    assert [l.split()[1] for l in out] == ["0x%X" % (0xFF00000 + e) for e in (0, 512, 1024, 1536)]
    assert mon.commands == (0x800 * 8) // (512 * 4)

    class ShortMon(FakeMon):
        def cmd(self, command, ceiling=60):
            self.commands += 1
            return "0000000000000000: 0x081d8003 0x00000000\n(qemu)"   # one entry, then nothing

    out = rhs.gart_dump(ShortMon({}), registers(0xFF00000, 0xFF00007, 0x1000, 0), bar0)
    assert out == ["gart 0xFF00000 00000000 081D8003", "gart_table truncated at entry 0xFF00001"]


def test_dma_targets_follow_the_drivers_shift_by_eight():
    # The register words are the amdgpu hold's own (work/evidence/iommu-faults.txt, 2026-11-30):
    # ring 0xFF00219000 of 8 KiB, write-backs at 0xFF00001040 and 0xFF00001000, IH 0xFF00209000 of
    # 64 KiB, no compute queue and no copy engine armed.
    v = {0xC100: 0xFF002190, 0xC2C4: 0x00, 0xC104: 0x0000090A, 0xC10C: 0x00001040, 0xC110: 0xFF}
    d = dict.fromkeys([off for _, off in rhs.DMA_REGS], 0)
    d.update({0x3E04: 0xFF002090, 0x3E00: 0x0001011C, 0x3E14: 0x00001000, 0x3E10: 0xFF})
    targets = [l for l in rhs.dma_targets(v, d) if l.startswith("target ")]
    assert targets == [
        "target ring0 gpu=0xFF00219000 size=0x2000",
        "target ring0_rptr_writeback gpu=0xFF00001040 size=0x4",
        "target ih gpu=0xFF00209000 size=0x10000",
        "target ih_wptr_writeback gpu=0xFF00001000 size=0x4"]
    d.update({0xD204: 0x00000100, 0xD208: 0xFF, 0xD200: 0x00000012, 0xD220: 0xFF, 0xD224: 0x00001080})
    targets = [l for l in rhs.dma_targets(v, d) if l.startswith("target sdma0")]
    assert targets == ["target sdma0 gpu=0xFF0000010000 size=0x800",
                       "target sdma0_rptr_writeback gpu=0xFF00001080 size=0x4"]
