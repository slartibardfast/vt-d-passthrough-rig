r"""The registers `read-hw-state.py` reads of the mode during a hold are the kernel's, read once, on a schedule.

The first boot of the pair (2026-12-08, legacy-unposted-20261208T220418Z) was cut to say what the card did
with the console. It ran six hundred seconds and left one register read of the card, taken by hand
thirty-two minutes after the guest had gone, because nothing in the loop called the instrument. This
file holds what the next boot owes that one: a table whose every name and offset is the amdgpu
header's own, so a guess has to be made in two files to survive; no register read twice; no register
whose read is not known to leave the card alone while a guest's driver is mid-sequence on it; and a
schedule that is dense where the mode is chosen and has let go of the monitor before the shutdown is
asked for.
"""
import importlib.util
import os
import re
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("read_hw_state", (RIG / "read-hw-state.py").as_posix())
hw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hw)

KERNEL = Path(os.environ.get("RIG_KERNEL_TREE", "/home/dconnolly/linux-zen-patched/src/linux-7.2.15"))
AMDGPU = KERNEL / "drivers/gpu/drm/amd/include/asic_reg/dce/dce_8_0_d.h"
RADEON = KERNEL / "drivers/gpu/drm/radeon/evergreen_reg.h"
# dce_8_0_d.h gives a dword index into BAR 5; evergreen_reg.h gives the byte offset.
DWORD = re.compile(r"^#define\s+mm([A-Za-z0-9_]+)\s+0x([0-9a-fA-F]+)\s*$")
BYTE = re.compile(r"^#define\s+([A-Za-z0-9_]+)\s+0x([0-9a-fA-F]+)\s*$")

MODE = dict(hw.MODE_REGS)
# What a read of is not known to leave alone: a table or a set of coefficients stepped through one
# index, a reply FIFO, an interrupt status, and anything whose name says what a write to it would do.
NOT_INERT = ("LUT", "COEF", "TBL", "INT_", "INTERRUPT", "CLEAR", "RESET", "TEST", "PWR", "POWER",
             "SNAPSHOT", "READBACK", "AUX", "AFMT", "AZALIA", "DMIF", "MCIF", "DCCG", "DIG", "PHY", "PLL")
PIPES = ("H_TOTAL", "H_BLANK_START_END", "H_SYNC_A", "V_TOTAL", "V_BLANK_START_END", "V_SYNC_A", "CONTROL",
         "BLANK_CONTROL", "INTERLACE_CONTROL", "STATUS", "STATUS_POSITION", "UPDATE_LOCK", "MASTER_EN")


def header(path, pattern, scale):
    out = {}
    if path.is_file():
        for line in path.read_text(errors="replace").splitlines():
            m = pattern.match(line.strip())
            if m:
                out.setdefault(m.group(1), int(m.group(2), 16) * scale)
    return out


@pytest.mark.skipif(not AMDGPU.is_file(), reason="the amdgpu headers are not on this machine")
def test_every_mode_name_and_offset_is_the_header_s():
    wanted = header(AMDGPU, DWORD, 4)
    missing = sorted(set(MODE) - set(wanted))
    assert not missing, "named here, absent from the header: %s" % ", ".join(missing)
    wrong = {k: (hex(MODE[k]), hex(wanted[k])) for k in MODE if MODE[k] != wanted[k]}
    assert not wrong, "offset disagrees with %s: %s" % (AMDGPU, wrong)


@pytest.mark.skipif(not (AMDGPU.is_file() and RADEON.is_file()), reason="the kernel headers are not on this machine")
def test_where_both_kernel_drivers_name_a_register_they_place_it_alike():
    """The radeon table was checked against one header; this checks it against the other driver's."""
    amdgpu = header(AMDGPU, DWORD, 4)
    agreed = 0
    for name, off in hw.DISPLAY_REGS:
        if name.startswith("EVERGREEN_CRTC_"):
            other = "CRTC0_" + name[len("EVERGREEN_"):]
        elif name.startswith("EVERGREEN_GRPH_"):
            other = name[len("EVERGREEN_"):]
        else:
            continue
        if other in amdgpu:
            assert amdgpu[other] == off, "%s is at 0x%X in %s and 0x%X in %s" % (
                other, amdgpu[other], AMDGPU.name, off, RADEON.name)
            agreed += 1
    assert agreed >= 14, "only %d of the sixteen were placed by both headers; the parse lost the rest" % agreed


def test_no_register_is_read_twice():
    seen = {}
    for name, off in hw.REGS:
        assert off not in seen, "0x%04X is read as %s and again as %s" % (off, seen[off], name)
        seen[off] = name


def test_nothing_is_read_whose_read_is_not_known_to_leave_the_card_alone():
    felt = {n: t for n in MODE for t in NOT_INERT if t in n}
    assert not felt, "a read of these is not known to be inert while a guest holds: %s" % felt


def test_the_mode_table_stays_inside_the_aperture_it_is_read_through():
    """A register outside the aperture reads as the next thing mapped, which looks like a value."""
    outside = {n: o for n, o in MODE.items() if o + 4 > 0x40000}
    assert not outside, "past the end of BAR 5: %s" % outside


def test_both_pipes_the_firmware_may_light_are_read_whole():
    """The firmware may put the panel on either of the first two pipes; a table of pipe 0 alone could miss it."""
    for pipe in (0, 1):
        for part in PIPES:
            assert "CRTC%d_CRTC_%s" % (pipe, part) in MODE, "pipe %d is read without its %s" % (pipe, part)
        for part in ("ENABLE", "CONTROL", "PRIMARY_SURFACE_ADDRESS", "PRIMARY_SURFACE_ADDRESS_HIGH", "PITCH",
                     "X_START", "Y_START", "X_END", "Y_END", "UPDATE"):
            assert ("DCP%d_" % pipe if pipe else "") + "GRPH_" + part in MODE
    for pipe in (2, 3, 4, 5):
        assert "CRTC%d_CRTC_CONTROL" % pipe in MODE, "a pipe whose control is not read can be on unseen"
    for part in ("VIEWPORT_START", "VIEWPORT_SIZE", "SCL_BYPASS_CONTROL"):
        for pipe in (0, 1):
            assert "SCL%d_%s" % (pipe, part) in MODE, "the scaler is what sizes the surface to the pipe"
    for part in ("RENDER_CONTROL", "MODE_CONTROL", "MEMORY_BASE_ADDRESS", "SURFACE_PITCH_SELECT"):
        assert "VGA_" + part in MODE, "the legacy console is drawn through the VGA block"
    assert "D1VGA_CONTROL" in MODE and "D2VGA_CONTROL" in MODE


def test_the_schedule_is_dense_where_the_mode_is_chosen_and_ends_before_the_close():
    at = hw.hold_schedule(600)
    assert at[:10] == list(range(1, 11)), "the first ten seconds, where the link comes up and the miniport loads, are read every second"
    assert at[10:] == [12, 15, 20, 30, 45, 60, 90, 120, 240, 360, 480]
    assert hw.hold_schedule(240) == at[:18], "a four-minute hold takes the same first eighteen and no more"
    for hold in (30, 120, 240, 600, 1200):
        got = hw.hold_schedule(hold)
        assert got == sorted(set(got)) and got[:min(10, hold - 1)] == list(range(1, min(10, hold - 1) + 1)), hold
        assert all(t < hold for t in got), hold
    assert hw.hold_schedule(30) == list(range(1, 11)), \
        "a short hold still reads its first ten seconds: that is the window the link comes up and the miniport loads in"
    for hold in (120, 240, 600, 1200):
        assert all(t + 90 < hold for t in hw.hold_schedule(hold)), \
            "a sample within ninety seconds of the hold's end still holds the monitor when the shutdown is asked for"


class FakeMon:
    """Answers `xp /Nwx 0xADDR` from a dictionary, eight words to a line as the monitor prints them."""

    def __init__(self, mem):
        self.mem = mem
        self.addresses = []

    def cmd(self, command, ceiling=60):
        m = re.match(r"xp /(\d+)wx 0x([0-9a-f]+)$", command)
        n, addr = int(m.group(1)), int(m.group(2), 16)
        self.addresses.append(addr)
        lines = []
        for i in range(0, n, 8):
            words = [self.mem.get(addr + (i + j) * 4, 0) for j in range(min(8, n - i))]
            lines.append("%016x: " % (addr + i * 4) + " ".join("0x%08x" % w for w in words))
        return "\n".join(lines) + "\n(qemu)"


BAR5, BAR0 = 0xFEB80000, 0xE0000000


def test_a_sample_reads_each_mode_register_once_at_its_own_offset():
    """The values are the after-exit read of 2026-12-08 for three of the registers; the rest are zero."""
    mon = FakeMon({BAR5 + 0x6E00: 0x697, BAR5 + 0x7A00: 0x697, BAR5 + 0x6D74: 0x00000500})
    out = hw.sample(mon, BAR5, BAR0, False)
    assert "reg CRTC0_CRTC_H_TOTAL 0x6E00 0x00000697" in out
    assert "reg CRTC1_CRTC_H_TOTAL 0x7A00 0x00000697" in out
    assert "reg SCL0_VIEWPORT_SIZE 0x6D74 0x00000500" in out
    assert "reg EVERGREEN_CRTC_CONTROL 0x6E70 0x00000000" in out, "the radeon-named sixteen are still read"
    named = [l.split()[1] for l in out if l.startswith("reg ")]
    assert len(named) == len(set(named)) == len(hw.REGS)
    assert mon.addresses.count(BAR5 + 0x6E00) == 1


def test_a_hold_writes_each_sample_to_the_file_before_the_next_is_taken(tmp_path, monkeypatch, capsys):
    """The launcher stops this sampler when the hold ends; ten minutes of samples must not die with it."""
    out = tmp_path / "hold.txt"
    clock = [0.0]
    monkeypatch.setattr(hw.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hw.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(hw, "Mon", lambda path: FakeMon({}))
    monkeypatch.setattr(hw, "bars", lambda mon, ceiling=120: (BAR0, BAR5))
    on_disk, real = [], hw.sample

    def counting(mon, bar5, bar0, ring, dma=False, ctx=None):
        on_disk.append(len(re.findall(r"(?m)^sample$", out.read_text())) if out.exists() else 0)
        return real(mon, bar5, bar0, ring, dma, ctx)

    monkeypatch.setattr(hw, "sample", counting)
    monkeypatch.setattr(sys, "argv", ["read-hw-state.py", "--out", str(out), "--hold", "600"])
    assert hw.main() == 0
    text = out.read_text()
    taken = len(re.findall(r"(?m)^sample$", text))
    assert on_disk == list(range(taken)), "a sample reached the file only after a later one was taken"
    assert taken == 1 + len(hw.hold_schedule(600))
    assert re.findall(r"(?m)^at ([0-9.]+)$", text) == ["%.1f" % t for t in [0.0] + hw.hold_schedule(600)]
    assert clock[0] == pytest.approx(float(hw.hold_schedule(600)[-1])), "the clock waited out the schedule"


def test_a_hold_that_loses_the_monitor_keeps_the_samples_it_had(tmp_path, monkeypatch, capsys):
    out = tmp_path / "hold.txt"
    clock = [0.0]
    monkeypatch.setattr(hw.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hw.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(hw, "bars", lambda mon, ceiling=120: (BAR0, BAR5))

    class Going(FakeMon):
        def cmd(self, command, ceiling=60):
            if clock[0] >= 2:
                raise BrokenPipeError(32, "Broken pipe")
            return super().cmd(command, ceiling)

    monkeypatch.setattr(hw, "Mon", lambda path: Going({}))
    monkeypatch.setattr(sys, "argv", ["read-hw-state.py", "--out", str(out), "--hold", "600"])
    assert hw.main() == 0
    text = out.read_text()
    assert len(re.findall(r"(?m)^sample$", text)) == 2
    assert "the monitor went away: [Errno 32] Broken pipe" in text
    assert clock[0] == 2, "nothing more was asked of a monitor that is gone"


def test_the_samples_take_their_old_path_unchanged(tmp_path, monkeypatch, capsys):
    out = tmp_path / "samples.txt"
    monkeypatch.setattr(hw, "Mon", lambda path: FakeMon({}))
    monkeypatch.setattr(hw, "bars", lambda mon, ceiling=120: (BAR0, BAR5))
    monkeypatch.setattr(hw.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["read-hw-state.py", "--out", str(out), "--samples", "3", "--interval", "5"])
    assert hw.main() == 0
    text = out.read_text()
    assert len(re.findall(r"(?m)^sample$", text)) == 3
    assert not re.findall(r"(?m)^at ", text), "`at` belongs to the hold's blocks alone"
