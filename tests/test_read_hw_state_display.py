r"""The display registers in `read-hw-state.py` are the kernel's, at the kernel's offsets.

The table exists because a host-side read asked for `GRPH_PRIMARY_SURFACE_ADDRESS` at `0x6110` and
`0x6a04`, found zeros at both, and reported that the scanout pointed at VRAM page 0. Neither address
is the register: the header places the GRPH block at 0x6800, and that window was never read. A label
that was guessed is the whole defect, so the pair is checked against the header text here, and the
mistake has to be made in two files to survive.
"""
import importlib.util
import os
import re
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("read_hw_state", (RIG / "read-hw-state.py").as_posix())
hw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hw)

KERNEL = Path(os.environ.get("RIG_KERNEL_TREE", "/home/dconnolly/linux-zen-patched/src/linux-7.2.15"))
HEADER = KERNEL / "drivers" / "gpu" / "drm" / "radeon" / "evergreen_reg.h"
DEFINE = re.compile(r"^#define\s+([A-Za-z0-9_]+)\s+0x([0-9a-fA-F]+)\s*$")

DISPLAY = dict(hw.DISPLAY_REGS)


@pytest.mark.skipif(not HEADER.is_file(), reason="the radeon headers are not on this machine")
def test_every_display_name_and_offset_is_the_header_s():
    wanted = {}
    for line in HEADER.read_text(errors="replace").splitlines():
        m = DEFINE.match(line.strip())
        if m and m.group(1) in DISPLAY:
            wanted[m.group(1)] = int(m.group(2), 16)
    missing = sorted(set(DISPLAY) - set(wanted))
    assert not missing, "named here, absent from the header: %s" % ", ".join(missing)
    wrong = {k: (DISPLAY[k], wanted[k]) for k in DISPLAY if DISPLAY[k] != wanted[k]}
    assert not wrong, "offset disagrees with %s: %s" % (HEADER, wrong)


def test_the_display_block_is_inside_the_aperture_it_is_read_through():
    """A register outside the aperture reads as the next thing mapped, which looks like a value."""
    bar5 = 0x40000
    outside = {n: o for n, o in DISPLAY.items() if o + 4 > bar5}
    assert not outside, "past the end of BAR 5: %s" % outside


def test_the_crtc_block_is_a_multiple_of_the_stride_the_header_describes():
    """The header says the pipes repeat; the table names CRTC0 only, so its base is the block start."""
    assert DISPLAY["EVERGREEN_GRPH_ENABLE"] == 0x6800, ("the GRPH entries are CRTC0's; if this moves, "
                                                       "the comment about adding CRTCN_REGISTER_OFFSET is a lie")
    assert DISPLAY["EVERGREEN_CRTC_CONTROL"] == 0x6E70


def test_the_surface_and_its_format_travel_together():
    """A scanout address is meaningless without the depth and pitch that decode it."""
    for name in ("EVERGREEN_GRPH_PRIMARY_SURFACE_ADDRESS", "EVERGREEN_GRPH_CONTROL",
                 "EVERGREEN_GRPH_PITCH", "EVERGREEN_GRPH_ENABLE"):
        assert name in DISPLAY, "%s is the part of the claim that makes the address readable" % name


def test_the_register_dump_asks_the_map_for_its_base_and_refuses_without_it():
    """`vga-dump.py` once read VRAM under a label that said registers; the base is now a fact it checks."""
    dump_spec = importlib.util.spec_from_file_location("vga_dump", (RIG / "vga-dump.py").as_posix())
    vd = importlib.util.module_from_spec(dump_spec)
    dump_spec.loader.exec_module(vd)

    class FakeMon:
        def __init__(self, tree):
            self.tree = tree

        def cmd(self, command, ceiling=60):
            assert command == "info mtree"
            return self.tree

    mapped = FakeMon("      00000000feb80000-00000000febbffff (prio 1, i/o): 0000:02:00.0 base BAR 5\n"
                     "      00000000e0000000-00000000efffffff (prio 1, i/o): 0000:02:00.0 base BAR 0\n")
    assert vd.reg_base(mapped) == 0xFEb80000
    unhelpful = FakeMon("      00000000e0000000-00000000efffffff (prio 1, i/o): 0000:02:00.0 base BAR 0\n")
    with pytest.raises(SystemExit) as refused:
        vd.reg_base(unhelpful)
    assert "not read from a guess" in str(refused.value), "the refusal has to say why it will not guess"


def test_the_master_enable_and_blank_bit_registers_are_read():
    """`the CRTC is running` and `its data is blanked` are different facts about the same black screen."""
    assert "EVERGREEN_CRTC_CONTROL" in DISPLAY and "EVERGREEN_CRTC_BLANK_CONTROL" in DISPLAY
    assert "EVERGREEN_CRTC_STATUS" in DISPLAY, "the vertical-blank bit is what says the pipe is ticking"
