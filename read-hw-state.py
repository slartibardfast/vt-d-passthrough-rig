#!/usr/bin/env python3
"""Read the card's CP, VM, MC and RLC registers through the monitor while a guest holds.

One monitor connection drives every read, because a second connection starves the first. BAR 5
is the register aperture and BAR 0 the VRAM aperture, and both addresses come from the
monitor's own map (`info mtree`), never from an assumption. The register names and offsets are
the radeon CIK header's; two words the header does not name carry their address as the name.

With --ring the script also follows the ring. `CP_RB0_BASE` holds the ring's GPU address
shifted right by eight (radeon si.c and cik.c write `gpu_addr >> 8`, and so does the vendor
driver). When the ring's page lies inside the GART that context 0 maps, the context-0 page
table is VRAM inside the FB window, so the page-table entry for the ring's page is read
through BAR 0, and the ring itself is read from guest memory with `xp` at the guest physical
address the entry names.

Usage: read-hw-state.py --out FILE [--samples N] [--interval SECONDS] [--hold SECONDS] [--ring] [--dma] [--monitor SOCK]

With --dma the sample also reads the registers that name the GPU's DMA targets (the ring, its
read-pointer write-back, the interrupt ring and its write pointer, the compute queue and the two
copy engines) and prints each as a `target` line with its GPU address and size.

With --gart, after the samples, every GART entry context 0 maps is read through BAR 0 and printed
as a `gart GPU_PAGE HI LO` line for each valid system entry.

With --hold SECONDS the samples follow hold_schedule instead of --samples and --interval, each
sample is written to the file as it is taken, and each block ends with an `at` line giving its
seconds after the first. The launcher uses this during a hold: on 2026-12-08 a boot whose whole
question was the card's mode ran six hundred seconds and left no register read of that time.
"""
import argparse
import datetime
import os
import re
import socket
import sys
import time

RIG = os.path.dirname(os.path.abspath(__file__))
PTE_ADDR = 0x000FFFFFFFFFF000
REGS = [
    ("GRBM_STATUS", 0x8010), ("GRBM_STATUS_SE0", 0x8014), ("GRBM_STATUS_SE1", 0x8018),
    ("GRBM_STATUS_SE2", 0x8038), ("GRBM_STATUS_SE3", 0x803C), ("GRBM_SOFT_RESET", 0x8020),
    ("CP_CPC_STATUS", 0x8210), ("CP_CPC_BUSY_STAT", 0x8214), ("CP_CPC_STALLED_STAT1", 0x8218),
    ("CP_CPF_STATUS", 0x821C), ("CP_CPF_BUSY_STAT", 0x8220), ("CP_CPF_STALLED_STAT1", 0x8224),
    ("CP_MEC_CNTL", 0x8234),
    ("CP_STALLED_STAT3", 0x8670), ("CP_STALLED_STAT1", 0x8674), ("CP_STALLED_STAT2", 0x8678),
    ("CP_0x867C", 0x867C), ("CP_STAT", 0x8680), ("CP_ME_CNTL", 0x86D8),
    ("CP_RB0_RPTR", 0x8700), ("CP_RB_WPTR_DELAY", 0x8704), ("CP_RB_WPTR_POLL_CNTL", 0x8708),
    ("SRBM_STATUS2", 0xE4C), ("SRBM_STATUS", 0xE50),
    ("VM_L2_CNTL", 0x1400), ("VM_L2_STATUS", 0x140C), ("VM_CONTEXT0_CNTL", 0x1410),
    ("VM_CONTEXT1_CNTL", 0x1414), ("VM_CONTEXT0_CNTL2", 0x1430),
    ("VM_0x14D4", 0x14D4), ("VM_0x14D8", 0x14D8),
    ("VM_CONTEXT1_PROTECTION_FAULT_STATUS", 0x14DC), ("VM_0x14E0", 0x14E0),
    ("VM_CONTEXT1_PROTECTION_FAULT_MCCLIENT", 0x14E4), ("VM_0x14F0", 0x14F0), ("VM_0x14F4", 0x14F4),
    ("VM_CONTEXT1_PROTECTION_FAULT_ADDR", 0x14FC), ("VM_0x14F8", 0x14F8),
    ("VM_CONTEXT0_PROTECTION_FAULT_DEFAULT_ADDR", 0x1518),
    ("VM_CONTEXT0_PAGE_TABLE_BASE_ADDR", 0x153C), ("VM_CONTEXT1_PAGE_TABLE_BASE_ADDR", 0x1540),
    ("VM_CONTEXT0_PAGE_TABLE_START_ADDR", 0x155C), ("VM_CONTEXT1_PAGE_TABLE_START_ADDR", 0x1560),
    ("VM_CONTEXT0_PAGE_TABLE_END_ADDR", 0x157C), ("VM_CONTEXT1_PAGE_TABLE_END_ADDR", 0x1580),
    ("MC_SHARED_CHMAP", 0x2004), ("MC_VM_FB_LOCATION", 0x2024), ("MC_VM_AGP_TOP", 0x2028),
    ("MC_VM_AGP_BOT", 0x202C), ("MC_VM_SYSTEM_APERTURE_LOW_ADDR", 0x2034),
    ("MC_VM_SYSTEM_APERTURE_HIGH_ADDR", 0x2038), ("MC_VM_SYSTEM_APERTURE_DEFAULT_ADDR", 0x203C),
    ("CP_RB0_BASE", 0xC100), ("CP_RB0_CNTL", 0xC104), ("CP_RB0_RPTR_ADDR", 0xC10C),
    ("CP_RB0_RPTR_ADDR_HI", 0xC110), ("CP_RB0_WPTR", 0xC114), ("CP_DEVICE_ID", 0xC12C),
    ("CP_RB_VMID", 0xC144), ("CP_PFP_UCODE_ADDR", 0xC150), ("CP_ME_RAM_RADDR", 0xC158),
    ("CP_ME_RAM_WADDR", 0xC15C), ("CP_CE_UCODE_ADDR", 0xC168), ("CP_MEC_ME1_UCODE_ADDR", 0xC170),
    ("CP_MEC_ME2_UCODE_ADDR", 0xC178), ("CP_CPF_DEBUG", 0xC200), ("CP_PQ_WPTR_POLL_CNTL", 0xC20C),
    ("CP_MAX_CONTEXT", 0xC2B8), ("CP_RB0_BASE_HI", 0xC2C4),
    ("RLC_CNTL", 0xC300), ("RLC_MC_CNTL", 0xC30C), ("RLC_LB_CNTR_MAX", 0xC348),
    ("RLC_CGTT_MGCG_OVERRIDE", 0xC420),
    ("SCRATCH_REG0", 0x30100), ("SCRATCH_REG1", 0x30104), ("SCRATCH_REG2", 0x30108),
    ("SCRATCH_REG3", 0x3010C), ("SCRATCH_REG4", 0x30110), ("SCRATCH_REG5", 0x30114),
    ("SCRATCH_REG6", 0x30118), ("SCRATCH_REG7", 0x3011C), ("SCRATCH_REG8", 0x30120),
    ("SCRATCH_REG9", 0x30124), ("SCRATCH_REG10", 0x30128), ("SCRATCH_REG11", 0x3012C),
    ("SCRATCH_REG12", 0x30130), ("SCRATCH_REG13", 0x30134), ("SCRATCH_REG14", 0x30138),
    ("SCRATCH_REG15", 0x3013C),
    ("RLC_LB_CNTL", 0xC364), ("RLC_SAVE_AND_RESTORE_BASE", 0xC374), ("RLC_PG_CNTL", 0xC40C),
]
# The display block, under the names the kernel's own header gives them, so a reader can grep the
# meaning rather than trust a label: drivers/gpu/drm/radeon/evergreen_reg.h, whose comment places the
# GRPH blocks at 0x6800, 0x7400, 0x10000... and the CRTC blocks at 0x6df0, 0x79f0, 0x105f0... The
# entries below are CRTC0's, at zero offset; a later pipe adds EVERGREEN_CRTCN_REGISTER_OFFSET.
# This table was added because a host-side read on 2026-12-06 asked for the surface address at
# 0x6110 and 0x6a04, found zeros, and reported them as the scanout pointing at page 0. Neither
# offset is the register; the block at 0x6800 was never read. tests/test_read_hw_state_display.py
# compares these pairs against the header, so the same mistake has to be made in two places to hide.
DISPLAY_REGS = [
    ("EVERGREEN_GRPH_ENABLE", 0x6800), ("EVERGREEN_GRPH_CONTROL", 0x6804),
    ("EVERGREEN_GRPH_LUT_10BIT_BYPASS_CONTROL", 0x6808),
    ("EVERGREEN_GRPH_PRIMARY_SURFACE_ADDRESS", 0x6810),
    ("EVERGREEN_GRPH_SECONDARY_SURFACE_ADDRESS", 0x6814),
    ("EVERGREEN_GRPH_PITCH", 0x6818),
    ("EVERGREEN_GRPH_PRIMARY_SURFACE_ADDRESS_HIGH", 0x681C),
    ("EVERGREEN_GRPH_SECONDARY_SURFACE_ADDRESS_HIGH", 0x6820),
    ("EVERGREEN_GRPH_X_START", 0x682C), ("EVERGREEN_GRPH_Y_START", 0x6830),
    ("EVERGREEN_GRPH_UPDATE", 0x6844),
    ("EVERGREEN_CRTC_V_BLANK_START_END", 0x6E34),
    ("EVERGREEN_CRTC_CONTROL", 0x6E70),          # bit 0 EVERGREEN_CRTC_MASTER_EN
    ("EVERGREEN_CRTC_BLANK_CONTROL", 0x6E74),    # bit 8 EVERGREEN_CRTC_BLANK_DATA_EN
    ("EVERGREEN_CRTC_STATUS", 0x6E8C),           # bit 0 EVERGREEN_CRTC_V_BLANK
    ("EVERGREEN_CRTC_STATUS_POSITION", 0x6E90),
]
REGS = REGS + DISPLAY_REGS
# The rest of what a reading of the mode needs, under the names of the kernel's amdgpu header for
# this display engine: drivers/gpu/drm/amd/include/asic_reg/dce/dce_8_0_d.h, whose numbers are
# dword indexes into BAR 5 and are multiplied by four here. The table above names sixteen. This
# one adds the pipe's totals and sync on each of the first two pipes, the surface's extent on
# both, the scaler and line buffer that size one to the other, the cursor and the legacy VGA
# block, and reads no register twice.
#
# The first boot of the pair (2026-12-08, legacy-unposted-20261208T220418Z) left one register
# read of the card, taken by hand thirty-two minutes after the guest had gone, and none from the
# six hundred seconds the guest held. Nothing in the loop called this script, so the card was
# asked about its mode only after everything that chose the mode had finished.
#
# The table keeps to configuration and status registers. It leaves out the look-up tables and
# scaler coefficients, the AUX and interrupt blocks, and anything named clear, reset, test or
# power: a read of one of those is not known to be inert, and a guest's driver is mid-sequence
# on this card while it is read. tests/test_read_hw_state_mode.py compares every pair with the
# header text.
MODE_REGS = [
    ("CRTC0_CRTC_H_TOTAL", 0x6E00), ("CRTC0_CRTC_H_BLANK_START_END", 0x6E04), ("CRTC0_CRTC_H_SYNC_A", 0x6E08),
    ("CRTC0_CRTC_V_TOTAL", 0x6E1C), ("CRTC0_CRTC_V_BLANK_START_END", 0x6E34), ("CRTC0_CRTC_V_SYNC_A", 0x6E38),
    ("CRTC0_CRTC_CONTROL", 0x6E70), ("CRTC0_CRTC_BLANK_CONTROL", 0x6E74), ("CRTC0_CRTC_INTERLACE_CONTROL", 0x6E78),
    ("CRTC0_CRTC_STATUS", 0x6E8C), ("CRTC0_CRTC_STATUS_POSITION", 0x6E90), ("CRTC0_CRTC_UPDATE_LOCK", 0x6ED4),
    ("CRTC0_CRTC_MASTER_EN", 0x6F08), ("CRTC1_CRTC_H_TOTAL", 0x7A00), ("CRTC1_CRTC_H_BLANK_START_END", 0x7A04),
    ("CRTC1_CRTC_H_SYNC_A", 0x7A08), ("CRTC1_CRTC_V_TOTAL", 0x7A1C), ("CRTC1_CRTC_V_BLANK_START_END", 0x7A34),
    ("CRTC1_CRTC_V_SYNC_A", 0x7A38), ("CRTC1_CRTC_CONTROL", 0x7A70), ("CRTC1_CRTC_BLANK_CONTROL", 0x7A74),
    ("CRTC1_CRTC_INTERLACE_CONTROL", 0x7A78), ("CRTC1_CRTC_STATUS", 0x7A8C), ("CRTC1_CRTC_STATUS_POSITION", 0x7A90),
    ("CRTC1_CRTC_UPDATE_LOCK", 0x7AD4), ("CRTC1_CRTC_MASTER_EN", 0x7B08), ("CRTC2_CRTC_CONTROL", 0x10670),
    ("CRTC3_CRTC_CONTROL", 0x11270), ("CRTC4_CRTC_CONTROL", 0x11E70), ("CRTC5_CRTC_CONTROL", 0x12A70),
    ("GRPH_ENABLE", 0x6800), ("GRPH_CONTROL", 0x6804), ("GRPH_PRIMARY_SURFACE_ADDRESS", 0x6810),
    ("GRPH_SECONDARY_SURFACE_ADDRESS", 0x6814), ("GRPH_PITCH", 0x6818), ("GRPH_PRIMARY_SURFACE_ADDRESS_HIGH",
    0x681C), ("GRPH_SECONDARY_SURFACE_ADDRESS_HIGH", 0x6820), ("GRPH_X_START", 0x682C), ("GRPH_Y_START", 0x6830),
    ("GRPH_X_END", 0x6834), ("GRPH_Y_END", 0x6838), ("GRPH_UPDATE", 0x6844), ("GRPH_FLIP_CONTROL", 0x6848),
    ("GRPH_SURFACE_ADDRESS_INUSE", 0x684C), ("GRPH_SURFACE_ADDRESS_HIGH_INUSE", 0x6860), ("DCP1_GRPH_ENABLE",
    0x7400), ("DCP1_GRPH_CONTROL", 0x7404), ("DCP1_GRPH_PRIMARY_SURFACE_ADDRESS", 0x7410),
    ("DCP1_GRPH_SECONDARY_SURFACE_ADDRESS", 0x7414), ("DCP1_GRPH_PITCH", 0x7418),
    ("DCP1_GRPH_PRIMARY_SURFACE_ADDRESS_HIGH", 0x741C), ("DCP1_GRPH_SECONDARY_SURFACE_ADDRESS_HIGH", 0x7420),
    ("DCP1_GRPH_X_START", 0x742C), ("DCP1_GRPH_Y_START", 0x7430), ("DCP1_GRPH_X_END", 0x7434), ("DCP1_GRPH_Y_END",
    0x7438), ("DCP1_GRPH_UPDATE", 0x7444), ("DCP1_GRPH_FLIP_CONTROL", 0x7448), ("DCP1_GRPH_SURFACE_ADDRESS_INUSE",
    0x744C), ("DCP1_GRPH_SURFACE_ADDRESS_HIGH_INUSE", 0x7460), ("SCL0_SCL_MODE", 0x6D08), ("SCL0_SCL_TAP_CONTROL",
    0x6D0C), ("SCL0_SCL_CONTROL", 0x6D10), ("SCL0_SCL_BYPASS_CONTROL", 0x6D14), ("SCL0_SCL_HORZ_FILTER_SCALE_RATIO",
    0x6D24), ("SCL0_SCL_VERT_FILTER_SCALE_RATIO", 0x6D30), ("SCL0_SCL_UPDATE", 0x6D44), ("SCL0_VIEWPORT_START",
    0x6D70), ("SCL0_VIEWPORT_SIZE", 0x6D74), ("SCL1_SCL_MODE", 0x7908), ("SCL1_SCL_BYPASS_CONTROL", 0x7914),
    ("SCL1_SCL_HORZ_FILTER_SCALE_RATIO", 0x7924), ("SCL1_SCL_VERT_FILTER_SCALE_RATIO", 0x7930), ("SCL1_SCL_UPDATE",
    0x7944), ("SCL1_VIEWPORT_START", 0x7970), ("SCL1_VIEWPORT_SIZE", 0x7974), ("LB0_LB_DATA_FORMAT", 0x6B00),
    ("LB0_LB_MEMORY_CTRL", 0x6B04), ("LB0_LB_MEMORY_SIZE_STATUS", 0x6B08), ("LB0_LB_DESKTOP_HEIGHT", 0x6B0C),
    ("LB1_LB_DATA_FORMAT", 0x7700), ("LB1_LB_DESKTOP_HEIGHT", 0x770C), ("CUR_SURFACE_ADDRESS", 0x699C),
    ("CUR_SURFACE_ADDRESS_HIGH", 0x69A4), ("CUR_SIZE", 0x69A0), ("CUR_POSITION", 0x69A8), ("CUR_HOT_SPOT", 0x69AC),
    ("CUR_UPDATE", 0x69B8), ("VGA_RENDER_CONTROL", 0x0300), ("VGA_SOURCE_SELECT", 0x03F0), ("VGA_MODE_CONTROL",
    0x0308), ("VGA_SURFACE_PITCH_SELECT", 0x030C), ("VGA_MEMORY_BASE_ADDRESS", 0x0310),
    ("VGA_MEMORY_BASE_ADDRESS_HIGH", 0x0324), ("VGA_DISPBUF1_SURFACE_ADDR", 0x0318), ("VGA_DISPBUF2_SURFACE_ADDR",
    0x0320), ("VGA_HDP_CONTROL", 0x0328), ("VGA_STATUS", 0x0340), ("VGA_MAIN_CONTROL", 0x0350),
    ("VGA_MEM_WRITE_PAGE_ADDR", 0x0048), ("VGA_MEM_READ_PAGE_ADDR", 0x004C), ("D1VGA_CONTROL", 0x0330),
    ("D2VGA_CONTROL", 0x0338)
]
# Each of the first two pipes is read whole, so the table repeats what the radeon-named one
# already reads of pipe 0 under the amdgpu name; those are left out here, and a register is read once.
REGS = REGS + [pair for pair in MODE_REGS if pair[1] not in {off for _, off in DISPLAY_REGS}]
RANGE = re.compile(r"^\s*([0-9a-f]{8,16})-([0-9a-f]{8,16})\s+.*BAR\s+(\d+)\s*$", re.I | re.M)
# The registers that name where the GPU's engines DMA (plan/0010#iommu-fault-decode), read with --dma.
# Offsets are radeon cikd.h's; every ring base is the GPU address shifted right by eight with the high
# word carrying bits 47:40, as gfx_v7_0.c writes them.
DMA_REGS = [
    ("IH_RB_CNTL", 0x3E00), ("IH_RB_BASE", 0x3E04), ("IH_RB_RPTR", 0x3E08), ("IH_RB_WPTR", 0x3E0C),
    ("IH_RB_WPTR_ADDR_HI", 0x3E10), ("IH_RB_WPTR_ADDR_LO", 0x3E14), ("IH_CNTL", 0x3E18),
    ("CP_HQD_PQ_BASE", 0xC934), ("CP_HQD_PQ_BASE_HI", 0xC938), ("CP_HQD_PQ_RPTR", 0xC93C),
    ("CP_HQD_PQ_WPTR", 0xC954),
    ("SDMA0_GFX_RB_CNTL", 0xD200), ("SDMA0_GFX_RB_BASE", 0xD204), ("SDMA0_GFX_RB_BASE_HI", 0xD208),
    ("SDMA0_GFX_RB_RPTR_ADDR_HI", 0xD220), ("SDMA0_GFX_RB_RPTR_ADDR_LO", 0xD224),
    ("SDMA1_GFX_RB_CNTL", 0xDA00), ("SDMA1_GFX_RB_BASE", 0xDA04), ("SDMA1_GFX_RB_BASE_HI", 0xDA08),
    ("SDMA1_GFX_RB_RPTR_ADDR_HI", 0xDA20), ("SDMA1_GFX_RB_RPTR_ADDR_LO", 0xDA24),
]
PAGE = 0xFFF


def dma_targets(v, d):
    """Register values to named DMA targets: `target NAME gpu=0x.. size=0x..`, zero targets skipped."""
    out = []
    for name, off in DMA_REGS:
        out.append("dma %s 0x%08X" % (name, d[off]))
    t = []

    def add(name, gpu, size):
        if gpu:
            t.append("target %s gpu=0x%X size=0x%X" % (name, gpu, size))

    add("ring0", ((v[0xC2C4] & 0xFF) << 40) | (v[0xC100] << 8), 8 << (v[0xC104] & 0x3F))
    add("ring0_rptr_writeback", v[0xC10C] | ((v[0xC110] & 0xFF) << 32), 4)
    # cik_ih.c and cik_sdma.c program RB_SIZE as log2(size in dwords) shifted left by one.
    add("ih", d[0x3E04] << 8, 4 << ((d[0x3E00] >> 1) & 0x1F))
    add("ih_wptr_writeback", d[0x3E14] | (d[0x3E10] << 32), 4)
    add("compute_hqd", ((d[0xC938] & 0xFF) << 40) | (d[0xC934] << 8), 0)
    for n, b in (("sdma0", 0xD204), ("sdma1", 0xDA04)):
        add(n, ((d[b + 4] & 0xFF) << 40) | (d[b] << 8), 4 << ((d[b - 4] >> 1) & 0x1F))
        add(n + "_rptr_writeback", d[b + 0x20] | (d[b + 0x1C] << 32), 4)
    return out + t


class Mon:
    """One monitor connection; each command is read until the prompt returns."""

    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(60)
        self.s.connect(path)
        self._until(b"(qemu)", 10)

    def _until(self, needle, ceiling):
        buf = b""
        end = time.monotonic() + ceiling
        while time.monotonic() < end:
            try:
                chunk = self.s.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            if needle in buf[-200:]:
                break
        return buf

    def cmd(self, command, ceiling=60):
        self.s.sendall(command.encode() + b"\n")
        raw = self._until(b"(qemu)", ceiling).decode(errors="replace")
        return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw).replace("\r", "")


def words(mon, addr, n):
    """n 32-bit words at a guest physical address, through the monitor's physical read."""
    out = mon.cmd("xp /%dwx 0x%x" % (n, addr))
    vals = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        vals += [int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{8})\b", line.split(":", 1)[1])]
    return vals[:n] if len(vals) >= n else vals


def bars(mon, ceiling=120):
    for _ in range(ceiling):
        out = mon.cmd("info mtree", 60)
        found = {int(m.group(3)): int(m.group(1), 16) for m in RANGE.finditer(out)}
        if 0 in found and 5 in found:
            return found[0], found[5]
        time.sleep(2)
    return None, None


def gart_dump(mon, v, bar0, chunk=512):
    """Every GART entry context 0 maps, read through BAR 0: `gart GPU_PAGE HI LO` for each valid system
    entry (bits 0 and 1 set in the low word). The table is VRAM inside the FB window, as the ring
    follow assumes. At most 1 GiB of aperture (262144 entries) is read, in `chunk`-word blocks."""
    start, end, base = v[0x155C], v[0x157C], v[0x153C]
    fb_base = (v[0x2024] & 0xFFFF) << 24
    if not base or end < start or end - start >= 0x40000:
        return ["gart_table unreadable start=0x%X end=0x%X base=0x%X" % (start, end, base)]
    n = end - start + 1
    table = (base << 12) - fb_base
    out = []
    for off in range(0, n * 8, chunk * 4):
        ws = words(mon, bar0 + table + off, chunk)
        for i in range(0, len(ws) - 1, 2):
            lo, hi = ws[i], ws[i + 1]
            if lo & 3 == 3:
                out.append("gart 0x%X %08X %08X" % (start + (off // 8) + i // 2, hi, lo))
        if len(ws) < chunk:
            out.append("gart_table truncated at entry 0x%X" % (start + off // 8 + len(ws) // 2))
            break
    return out


def gart_region(v):
    """The GART table's BAR 0 offset and size in bytes, from the context-0 registers, or None."""
    start, end, base = v[0x155C], v[0x157C], v[0x153C]
    fb_base = (v[0x2024] & 0xFFFF) << 24
    if not base or end < start or end - start >= 0x40000:
        return None
    return (base << 12) - fb_base, (end - start + 1) * 8


def gart_dump_file(mon, v, bar0, path):
    """Bulk-copy the whole GART table to `path` with one `pmemsave`, for a sampling of the window
    while the driver has its bindings in place. Returns a `pmem-gart` line for the evidence."""
    region = gart_region(v)
    if region is None:
        return ["pmem-gart unreadable start=0x%X end=0x%X base=0x%X" % (v[0x155C], v[0x157C], v[0x153C])]
    off, size = region
    mon.cmd("pmemsave 0x%x 0x%x %s" % (bar0 + off, size, path), 300)
    return ["pmem-gart 0x%X 0x%X %s" % (off, size, path)]


def sample(mon, bar5, bar0, ring, dma=False, ctx=None):
    out = ["sample", "time %s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "bar5 0x%x" % bar5, "bar0 0x%x" % bar0]
    v = {}
    for name, off in REGS:
        got = words(mon, bar5 + off, 1)
        if not got:
            raise SystemExit("no answer at BAR 5 + 0x%04X (%s)" % (off, name))
        v[off] = got[0]
        out.append("reg %s 0x%04X 0x%08X" % (name, off, got[0]))
    if ctx is not None:
        ctx.update(v)
    if dma:
        d = {}
        for name, off in DMA_REGS:
            got = words(mon, bar5 + off, 1)
            if not got:
                raise SystemExit("no answer at BAR 5 + 0x%04X (%s)" % (off, name))
            d[off] = got[0]
        out += dma_targets(v, d)
    ring_addr = v[0xC100] << 8
    start, end = v[0x155C], v[0x157C]
    fb = v[0x2024]
    fb_base = (fb & 0xFFFF) << 24
    out.append("ring_addr 0x%X" % ring_addr)
    out.append("gart_pages 0x%X 0x%X" % (start, end))
    out.append("fb_window 0x%X 0x%X" % (fb_base, (((fb >> 16) & 0xFFFF) << 24) + 0xFFFFFF))
    if ring:
        page = ring_addr >> 12
        if v[0xC100] and start <= page <= end and v[0x153C]:
            table = v[0x153C] << 12
            entry = page - start
            pte_off = table - fb_base + entry * 8
            pair = words(mon, bar0 + pte_off, 2)
            out.append("pte_bar0 0x%X" % pte_off)
            if len(pair) < 2:
                out.append("pte unreadable")
            else:
                lo, hi = pair
                out.append("pte 0x%08X 0x%08X" % (lo, hi))
                pte = (hi << 32) | lo
                out.append("pte_addr 0x%X pte_flags 0x%X" % (pte & PTE_ADDR, pte & ~PTE_ADDR & 0xFFFFFFFFFFFFFFFF))
                if pte & PTE_ADDR:
                    for i, w in enumerate(words(mon, (pte & PTE_ADDR) + (ring_addr & 0xFFF), 64)):
                        out.append("ring_word %d 0x%08X" % (i, w))
        else:
            out.append("ring_scope outside-context-0")
    return out


def hold_schedule(hold):
    """Seconds after the first sample at which a hold of `hold` seconds takes its other samples.

    Dense where the mode is chosen and sparse once it has settled. On 2026-12-08 the link was
    live at five seconds, the miniport's file was first opened at eight, the session's picture was
    on the panel at twenty-five, and a frame taken at forty-five matched one taken at three
    hundred. The first ten seconds are always read. After them no sample is taken within ninety
    seconds of the end of the hold, because the monitor takes one connection and the launcher
    needs it to ask for the shutdown.
    """
    at = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 30, 45, 60, 90, 120]
    later = 240
    while later + 90 < hold:
        at.append(later)
        later += 120
    return [t for t in at if t < hold and (t <= 10 or t + 90 < hold)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--samples", type=int, default=1)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--hold", type=float, metavar="SECONDS",
                    help="sample on the schedule a hold of this many seconds needs, instead of --samples "
                         "and --interval, and write each sample to the file as it is taken")
    ap.add_argument("--ring", action="store_true")
    ap.add_argument("--dma", action="store_true")
    ap.add_argument("--gart", action="store_true")
    ap.add_argument("--gart-file", metavar="PATH",
                    help="bulk-copy the whole GART table to PATH with one pmemsave (a probe-window sample)")
    ap.add_argument("--ministate", action="store_true",
                    help="only the four registers that place the GART, then the --gart-file copy: fast "
                         "enough to land inside the driver's probe window")
    ap.add_argument("--freeze-on", metavar="OFFSET[:MASK]",
                    help="poll BAR 5 + OFFSET until (value & MASK) is nonzero after being zero once, then "
                         "send the monitor `stop`: the guest is frozen with whatever the driver had written")
    ap.add_argument("--freeze-on-log", metavar="PATH:REGEX",
                    help="poll PATH for REGEX, then send the monitor `stop` (a console line is cheaper to "
                         "watch than a register and can print at loglevel 8)")
    ap.add_argument("--resume", action="store_true", help="send `cont` at the end after a --freeze-on")
    ap.add_argument("--peek", action="append", default=[], metavar="BAR0_OFFSET:WORDS",
                    help="raw words at a BAR 0 offset, printed as `peek` lines whatever they hold")
    ap.add_argument("--monitor", default=os.path.join(RIG, "mon.sock"))
    a = ap.parse_args()
    mon = Mon(a.monitor)
    bar0, bar5 = bars(mon)
    if bar0 is None:
        raise SystemExit("BAR 0 and BAR 5 not both on the monitor's map")
    lines = []
    ctx = {}
    stopped = resumed = False
    try:
        if a.freeze_on_log:
            path, _, pattern = a.freeze_on_log.partition(":")
            watch = re.compile(pattern)
            hit, start = False, time.monotonic()
            while time.monotonic() - start < 120:
                try:
                    if watch.search(open(path, "rb").read().decode("utf-8", "replace")):
                        hit = True
                        break
                except OSError:
                    pass
                time.sleep(0.01)
            if not hit:
                raise SystemExit("freeze-on-log: %s never matched %r within 120 s" % (path, pattern))
            mon.cmd("stop", 10)
            stopped = True
            lines.append("frozen-log %s" % pattern)
        if a.freeze_on:
            off, _, mask = a.freeze_on.partition(":")
            off = int(off, 0)
            mask = int(mask, 0) if mask else 0xFFFFFFFF
            armed, hit, start = False, None, time.monotonic()
            while time.monotonic() - start < 120:
                got = words(mon, bar5 + off, 1)
                if not got:
                    break
                if not (got[0] & mask):
                    armed = True
                elif armed:
                    hit = got[0]
                    break
                time.sleep(0.005)
            if hit is None:
                raise SystemExit("freeze-on: 0x%04X never became nonzero within 120 s" % off)
            mon.cmd("stop", 10)
            stopped = True
            lines.append("frozen 0x%04X 0x%08X" % (off, hit))
        if a.ministate:
            for name, off in (("VM_CONTEXT0_PAGE_TABLE_BASE_ADDR", 0x153C),
                              ("VM_CONTEXT0_PAGE_TABLE_START_ADDR", 0x155C),
                              ("VM_CONTEXT0_PAGE_TABLE_END_ADDR", 0x157C),
                              ("MC_VM_FB_LOCATION", 0x2024)):
                got = words(mon, bar5 + off, 1)
                if not got:
                    raise SystemExit("no answer at BAR 5 + 0x%04X (%s)" % (off, name))
                ctx[off] = got[0]
                lines.append("reg %s 0x%04X 0x%08X" % (name, off, got[0]))
            if a.gart_file:
                lines += gart_dump_file(mon, ctx, bar0, a.gart_file)
        if a.hold:
            began = time.monotonic()
            for at in [0.0] + hold_schedule(a.hold):
                time.sleep(max(0.0, began + at - time.monotonic()))
                try:
                    lines += sample(mon, bar5, bar0, a.ring, a.dma, ctx) + ["at %.1f" % at, ""]
                except OSError as gone:
                    lines += ["the monitor went away: %s" % gone, ""]
                    break
                # On disk as it is taken. The launcher stops this sampler before it asks for the
                # shutdown, and ten minutes of samples must not live only in this process.
                with open(a.out, "w") as f:
                    f.write("\n".join(lines) + "\n")
        else:
            for n in range(0 if a.ministate else a.samples):
                if n:
                    time.sleep(a.interval)
                lines += sample(mon, bar5, bar0, a.ring, a.dma, ctx) + [""]
        if a.gart:
            lines += gart_dump(mon, ctx, bar0) + [""]
        if a.gart_file and not a.ministate:
            lines += gart_dump_file(mon, ctx, bar0, a.gart_file) + [""]
        for spec in a.peek:
            off, count = spec.split(":")
            off, count = int(off, 0), int(count, 0)
            got = words(mon, bar0 + off, count)
            lines.append("peek 0x%X %d" % (off, len(got)))
            lines += ["peek 0x%X 0x%08X" % (off + i * 4, w) for i, w in enumerate(got)]
            lines.append("")
        if stopped and a.resume:
            mon.cmd("cont", 10)
            resumed = True
            lines.append("resumed")
    finally:
        if stopped and not resumed:
            mon.cmd("cont", 10)
            lines.append("resumed-after-error")
        with open(a.out, "w") as f:
            f.write("\n".join(lines) + "\n")
    gart = [l for l in lines if l.startswith("gart")]
    print("gart entries context 0 maps: %d%s" % (len([l for l in gart if l.startswith("gart 0x")]),
                                                 "" if all(l.startswith("gart 0x") for l in gart) else " (" + "; ".join(l for l in gart if not l.startswith("gart 0x")) + ")"))
    print("\n".join(l for l in lines if l.startswith(("bar5", "bar0", "reg GRBM_STATUS ", "reg CP_STAT ", "reg CP_RB0_BASE ", "reg VM_CONTEXT0_CNTL ", "reg VM_CONTEXT0_PAGE_TABLE_BASE_ADDR ", "reg VM_CONTEXT0_PAGE_TABLE_START_ADDR ", "reg MC_VM_FB_LOCATION ", "ring_", "gart_", "gart ", "pmem-gart", "pte", "dma ", "target ", "peek"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
