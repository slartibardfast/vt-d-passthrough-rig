#!/usr/bin/env python3
"""
hawaii_cfg_reset.py - host-side replay of QEMU's vfio_radeon_reset quirk for a
Hawaii GPU, with witnesses that show whether the reset actually acted.

Stdlib only. Run as root on the host, with NO process holding the device's
VFIO group/cdev open (the script refuses otherwise).

Modes
  probe  read-only: config identity, power state, CONFIG_MEMSIZE, SMC state,
         witness registers. Writes nothing except the PCI COMMAND register
         (memory decode on, then restored) and power/control (restored).
  reset  probe, then the QEMU sequence: memory-only decode, SMC-running check,
         GFX-only scope toggle, config write 0x39d5e86b @ 0x7c, poll
         CONFIG_MEMSIZE, SMC reset + SMC clock disable, restore COMMAND.
         Adds a sentinel write to SCRATCH_REG0 before the reset, and a
         no-sleep poll so a short 0xffffffff window is not missed.
  baco   the kernel's own BACO reset for Hawaii (ci_baco.c), replayed from
         the host: enter runs the gpio, fb_req_rej, use_bclk, turn_off_plls
         and enter tables; exit waits 20 ms and runs exit_baco_tbl then
         clean_baco_tbl; the default action "cycle" runs enter then exit,
         which is what amdgpu's BACO reset does. Every register goes through
         BAR5 at mm index times four, the one-window mapping this campaign
         has live-verified. The tables are resolved from the downloaded
         asic_reg headers by resolve-ci-baco.py and recorded with each
         constant's name for re-derivation. Guards: the VFIO holder refusal,
         the ffff hard stop, and a live MMIO window requirement
         (CONFIG_MEMSIZE nonzero and not ffffffff), because BACO drives the
         chip's clock and power state machines. Not yet run on hardware.
  quiesce the engine-halt preamble radeon's cik_gpu_pci_config_reset runs
         before its config reset (cik.c:5136): CP ME, PFP and CE halt,
         MEC ME1 and ME2 halt, both SDMA engines halted, RLC stopped with
         its GUI idle interrupts off and the SERDES busy waits bounded,
         then an MC-idle poll on SRBM_STATUS. With --quiesce the reset mode
         runs this preamble before the sentinel and the 0x7c write.
         Recorded deltas from radeon: cik_fini_cg and cik_fini_pg (clock and
         power gating teardown) are not ported, and evergreen_mc_stop's
         display and MC-arbitration steps are replaced by the idle poll
         alone, on the argument that the quiesce runs under a guest driver
         that has already quiesced the display path. Not yet run.
  softreset the reviewer's C1: the quiesce preamble, then radeon's GRBM
         soft reset over the CP family bits (CP, RLC, GFX, CPF, CPC, CPG
         at GRBM_SOFT_RESET 0x8020, a BAR5 byte address the campaign's own
         host sample has read live), then the SMC halt, and no config write
         anywhere. This is the MMIO-only reset a firmware hook could run,
         and the question it answers is whether SeaBIOS needs BACO at all.
         Witnesses: the wedge signature registers (CP_STAT, CPF_STATUS,
         STALLED_STAT1/2/3) before and after, CONFIG_MEMSIZE, identity.
         Not yet run on hardware.

Sequence and index values follow QEMU hw/vfio/pci-quirks.c (vfio_radeon_reset,
vfio_radeon_smc_is_running, vfio_radeon_set_gfx_only_reset).

Exit codes: 0 ran to completion (read the verdict fields), 2 refused before
touching hardware, 3 the card read 0xffff config (STOP, cold boot needed).
"""
import argparse
import ctypes
import json
import mmap
import os
import sys
import time

RESET_MAGIC = 0x39D5E86B
CFG_RESET_OFF = 0x7C
PCI_COMMAND = 0x04
PCI_COMMAND_MEMORY = 0x0002

# BAR5 register byte offsets
CONFIG_MEMSIZE = 0x5428
SMC_IND_INDEX = 0x200
SMC_IND_DATA = 0x204
# SMC indirect indices (as used by QEMU)
SMC_SYSCON_RESET_CNTL = 0x80000000
SMC_SYSCON_CLOCK_CNTL_0 = 0x80000004
SMC_PC_C = 0x80000370
FUSE_IDX = 0xC00C0000
MISC_IDX = 0xC0000010

HAWAII_IDS = {0x67A0, 0x67A1, 0x67A2, 0x67A8, 0x67A9, 0x67AA,
              0x67B0, 0x67B1, 0x67B8, 0x67B9, 0x67BA, 0x67BE}

SENTINEL = 0x5EED1E55


def now_ns():
    return time.perf_counter_ns()


class Dev:
    def __init__(self, root, bdf):
        self.path = os.path.join(root, "sys/bus/pci/devices", bdf)
        self.bdf = bdf

    def attr(self, name, default=None):
        try:
            with open(os.path.join(self.path, name)) as f:
                return f.read().strip()
        except OSError:
            return default

    def set_attr(self, name, value):
        with open(os.path.join(self.path, name), "w") as f:
            f.write(value)

    def cfg_read(self, off, size):
        fd = os.open(os.path.join(self.path, "config"), os.O_RDONLY)
        try:
            b = os.pread(fd, size, off)
        finally:
            os.close(fd)
        if len(b) != size:
            raise OSError("short config read at 0x%x" % off)
        return int.from_bytes(b, "little")

    def cfg_write(self, off, size, val):
        fd = os.open(os.path.join(self.path, "config"), os.O_WRONLY)
        try:
            n = os.pwrite(fd, val.to_bytes(size, "little"), off)
        finally:
            os.close(fd)
        return n


class Bar:
    def __init__(self, path):
        self.size = os.path.getsize(path)
        self.fd = os.open(path, os.O_RDWR | os.O_SYNC)
        self.mm = mmap.mmap(self.fd, self.size, mmap.MAP_SHARED,
                            mmap.PROT_READ | mmap.PROT_WRITE)

    def rd(self, off):
        # 32-bit load through a ctypes view; the temporary is released at once
        return ctypes.c_uint32.from_buffer(self.mm, off).value

    def wr(self, off, val):
        ctypes.c_uint32.from_buffer(self.mm, off).value = val & 0xFFFFFFFF

    def smc_rd(self, idx):
        self.wr(SMC_IND_INDEX, idx)
        return self.rd(SMC_IND_DATA)

    def close(self):
        self.mm.close()
        os.close(self.fd)


def vfio_holders(root, dev):
    """Return a list of 'pid:comm -> target' for processes holding this
    device's VFIO group node or any VFIO cdev."""
    try:
        grp = os.path.basename(os.readlink(os.path.join(dev.path, "iommu_group")))
    except OSError:
        grp = None
    cdevs = set()
    vdir = os.path.join(dev.path, "vfio-dev")
    if os.path.isdir(vdir):
        for n in os.listdir(vdir):
            cdevs.add("/dev/vfio/devices/" + n)
    targets = set(cdevs)
    if grp:
        targets.add("/dev/vfio/" + grp)
    hits = []
    proc = os.path.join(root, "proc")
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        fddir = os.path.join(proc, pid, "fd")
        try:
            fds = os.listdir(fddir)
        except OSError:
            continue
        for fd in fds:
            try:
                t = os.readlink(os.path.join(fddir, fd))
            except OSError:
                continue
            if t in targets:
                try:
                    with open(os.path.join(proc, pid, "comm")) as f:
                        comm = f.read().strip()
                except OSError:
                    comm = "?"
                hits.append("%s:%s -> %s" % (pid, comm, t))
    return grp, sorted(targets), hits


def snapshot(bar, offs):
    s = {
        "config_memsize": bar.rd(CONFIG_MEMSIZE),
        "smc_clock_cntl_0": bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0),
        "smc_pc_c": bar.smc_rd(SMC_PC_C),
    }
    for name, off in offs.items():
        s[name] = bar.rd(off)
    s["smc_running"] = (not (s["smc_clock_cntl_0"] & 1)) and s["smc_pc_c"] >= 0x20100
    return s


def hexify(d):
    out = {}
    for k, v in d.items():
        if isinstance(v, bool) or not isinstance(v, int):
            out[k] = v
        else:
            out[k] = "0x%08x" % v
    return out



# The BACO command tables, resolved from ci_baco.c and the asic_reg headers by
# resolve-ci-baco.py (unresolved-token count: zero). Row shape follows
# common_baco.c's struct baco_cmd_entry {cmd, reg_offset, mask, shift, timeout,
# val}; mm is the SI dword index and the BAR5 byte offset is mm times four.
BACO_TABLES = json.loads(r"""
{
 "gpio_tbl": [
  {
   "cmd": "CMD_WRITE",
   "mm": 388,
   "mm_name": "mmGPIOPAD_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 403,
   "mm_name": "mmGPIOPAD_PD_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 402,
   "mm_name": "mmGPIOPAD_PU_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 386,
   "mm_name": "mmGPIOPAD_MASK",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 4286054399,
   "val_name": "0xff77ffff"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 6474,
   "mm_name": "mmDC_GPIO_DVODATA_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 6472,
   "mm_name": "mmDC_GPIO_DVODATA_MASK",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 4294967295,
   "val_name": "0xffffffff"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 6470,
   "mm_name": "mmDC_GPIO_GENERIC_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 6468,
   "mm_name": "mmDC_GPIO_GENERIC_MASK",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 53687091,
   "val_name": "0x03333333"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 6502,
   "mm_name": "mmDC_GPIO_SYNCA_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 6500,
   "mm_name": "mmDC_GPIO_SYNCA_MASK",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 4369,
   "val_name": "0x00001111"
  }
 ],
 "enable_fb_req_rej_tbl": [
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3224371236,
   "val_name": "0xC0300024"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 1,
   "mask_name": "0x1",
   "shift": 0,
   "shift_name": "0x0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 5412,
   "mm_name": "mmBIF_FB_EN",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  }
 ],
 "use_bclk_tbl": [
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468672,
   "val_name": "ixCG_SPLL_FUNC_CNTL"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 8,
   "mask_name": "CG_SPLL_FUNC_CNTL__SPLL_BYPASS_EN_MASK",
   "shift": 3,
   "shift_name": "CG_SPLL_FUNC_CNTL__SPLL_BYPASS_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468676,
   "val_name": "ixCG_SPLL_FUNC_CNTL_2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 4194304,
   "mask_name": "CG_SPLL_FUNC_CNTL_2__SPLL_BYPASS_CHG_MASK",
   "shift": 22,
   "shift_name": "CG_SPLL_FUNC_CNTL_2__SPLL_BYPASS_CHG__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468700,
   "val_name": "ixCG_SPLL_STATUS"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 2,
   "mask_name": "CG_SPLL_STATUS__SPLL_CHG_STATUS_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 4294967295,
   "timeout_name": "0xffffffff",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468676,
   "val_name": "ixCG_SPLL_FUNC_CNTL_2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 4194304,
   "mask_name": "CG_SPLL_FUNC_CNTL_2__SPLL_BYPASS_CHG_MASK",
   "shift": 22,
   "shift_name": "CG_SPLL_FUNC_CNTL_2__SPLL_BYPASS_CHG__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 8388608,
   "mask_name": "CG_SPLL_FUNC_CNTL_2__SPLL_CTLREQ_CHG_MASK",
   "shift": 23,
   "shift_name": "CG_SPLL_FUNC_CNTL_2__SPLL_CTLREQ_CHG__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468700,
   "val_name": "ixCG_SPLL_STATUS"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 2,
   "mask_name": "CG_SPLL_STATUS__SPLL_CHG_STATUS_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 4294967295,
   "timeout_name": "0xffffffff",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468676,
   "val_name": "ixCG_SPLL_FUNC_CNTL_2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 8388608,
   "mask_name": "CG_SPLL_FUNC_CNTL_2__SPLL_CTLREQ_CHG_MASK",
   "shift": 23,
   "shift_name": "CG_SPLL_FUNC_CNTL_2__SPLL_CTLREQ_CHG__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468720,
   "val_name": "0xC0500170"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 67108864,
   "mask_name": "0x4000000",
   "shift": 26,
   "shift_name": "0x1a",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468764,
   "val_name": "ixMPLL_BYPASSCLK_SEL"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 65280,
   "mask_name": "MPLL_BYPASSCLK_SEL__MPLL_CLKOUT_SEL_MASK",
   "shift": 8,
   "shift_name": "MPLL_BYPASSCLK_SEL__MPLL_CLKOUT_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2796,
   "mm_name": "mmMPLL_CNTL_MODE",
   "mask": 256,
   "mask_name": "MPLL_CNTL_MODE__MPLL_SW_DIR_CONTROL_MASK",
   "shift": 8,
   "shift_name": "MPLL_CNTL_MODE__MPLL_SW_DIR_CONTROL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2796,
   "mm_name": "mmMPLL_CNTL_MODE",
   "mask": 2048,
   "mask_name": "MPLL_CNTL_MODE__MPLL_MCLK_SEL_MASK",
   "shift": 11,
   "shift_name": "MPLL_CNTL_MODE__MPLL_MCLK_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  }
 ],
 "turn_off_plls_tbl": [
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 316,
   "mm_name": "mmDISPPLL_BG_CNTL",
   "mask": 1,
   "mask_name": "DISPPLL_BG_CNTL__DISPPLL_BG_PDN_MASK",
   "shift": 0,
   "shift_name": "DISPPLL_BG_CNTL__DISPPLL_BG_PDN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468868,
   "val_name": "ixCG_CLKPIN_CNTL_DC"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 1,
   "mask_name": "CG_CLKPIN_CNTL_DC__OSC_EN_MASK",
   "shift": 0,
   "shift_name": "CG_CLKPIN_CNTL_DC__OSC_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 7168,
   "mask_name": "CG_CLKPIN_CNTL_DC__XTALIN_SEL_MASK",
   "shift": 10,
   "shift_name": "CG_CLKPIN_CNTL_DC__XTALIN_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5895,
   "mm_name": "mmPLL_CNTL",
   "mask": 1,
   "mask_name": "PLL_CNTL__PLL_RESET_MASK",
   "shift": 0,
   "shift_name": "PLL_CNTL__PLL_RESET__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5895,
   "mm_name": "mmPLL_CNTL",
   "mask": 2,
   "mask_name": "PLL_CNTL__PLL_POWER_DOWN_MASK",
   "shift": 1,
   "shift_name": "PLL_CNTL__PLL_POWER_DOWN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5895,
   "mm_name": "mmPLL_CNTL",
   "mask": 4,
   "mask_name": "PLL_CNTL__PLL_BYPASS_CAL_MASK",
   "shift": 2,
   "shift_name": "PLL_CNTL__PLL_BYPASS_CAL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468672,
   "val_name": "ixCG_SPLL_FUNC_CNTL"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 1,
   "mask_name": "CG_SPLL_FUNC_CNTL__SPLL_RESET_MASK",
   "shift": 0,
   "shift_name": "CG_SPLL_FUNC_CNTL__SPLL_RESET__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 2,
   "mask_name": "CG_SPLL_FUNC_CNTL__SPLL_PWRON_MASK",
   "shift": 1,
   "shift_name": "CG_SPLL_FUNC_CNTL__SPLL_PWRON__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468720,
   "val_name": "0xC0500170"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 33554432,
   "mask_name": "0x2000000",
   "shift": 25,
   "shift_name": "0x19",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 134217728,
   "mask_name": "0x8000000",
   "shift": 27,
   "shift_name": "0x1b",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2796,
   "mm_name": "mmMPLL_CNTL_MODE",
   "mask": 2147483648,
   "mask_name": "MPLL_CNTL_MODE__GLOBAL_MPLL_RESET_MASK",
   "shift": 31,
   "shift_name": "MPLL_CNTL_MODE__GLOBAL_MPLL_RESET__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x1"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 2805,
   "mm_name": "mmMPLL_CONTROL",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 6,
   "val_name": "0x00000006"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 2636,
   "mm_name": "mmMC_IO_RXCNTL_DPHY0_D0",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 30528,
   "val_name": "0x00007740"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 2642,
   "mm_name": "mmMC_IO_RXCNTL_DPHY0_D1",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 30528,
   "val_name": "0x00007740"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 2637,
   "mm_name": "mmMC_IO_RXCNTL_DPHY1_D0",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 30528,
   "val_name": "0x00007740"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 2643,
   "mm_name": "mmMC_IO_RXCNTL_DPHY1_D1",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 30528,
   "val_name": "0x00007740"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2792,
   "mm_name": "mmMCLK_PWRMGT_CNTL",
   "mask": 256,
   "mask_name": "MCLK_PWRMGT_CNTL__MRDCK0_PDNB_MASK",
   "shift": 8,
   "shift_name": "MCLK_PWRMGT_CNTL__MRDCK0_PDNB__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2792,
   "mm_name": "mmMCLK_PWRMGT_CNTL",
   "mask": 512,
   "mask_name": "MCLK_PWRMGT_CNTL__MRDCK1_PDNB_MASK",
   "shift": 9,
   "shift_name": "MCLK_PWRMGT_CNTL__MRDCK1_PDNB__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2772,
   "mm_name": "mmMC_SEQ_CNTL_2",
   "mask": 16,
   "mask_name": "MC_SEQ_CNTL_2__DRST_PU_MASK",
   "shift": 4,
   "shift_name": "MC_SEQ_CNTL_2__DRST_PU__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 2772,
   "mm_name": "mmMC_SEQ_CNTL_2",
   "mask": 32,
   "mask_name": "MC_SEQ_CNTL_2__DRST_PD_MASK",
   "shift": 5,
   "shift_name": "MC_SEQ_CNTL_2__DRST_PD__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468772,
   "val_name": "ixCG_CLKPIN_CNTL_2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 8,
   "mask_name": "CG_CLKPIN_CNTL_2__FORCE_BIF_REFCLK_EN_MASK",
   "shift": 3,
   "shift_name": "CG_CLKPIN_CNTL_2__FORCE_BIF_REFCLK_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468764,
   "val_name": "ixMPLL_BYPASSCLK_SEL"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 65280,
   "mask_name": "MPLL_BYPASSCLK_SEL__MPLL_CLKOUT_SEL_MASK",
   "shift": 8,
   "shift_name": "MPLL_BYPASSCLK_SEL__MPLL_CLKOUT_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 4,
   "val_name": "0x4"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468780,
   "val_name": "ixMISC_CLK_CTRL"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 255,
   "mask_name": "MISC_CLK_CTRL__DEEP_SLEEP_CLK_SEL_MASK",
   "shift": 0,
   "shift_name": "MISC_CLK_CTRL__DEEP_SLEEP_CLK_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 65280,
   "mask_name": "MISC_CLK_CTRL__ZCLK_SEL_MASK",
   "shift": 8,
   "shift_name": "MISC_CLK_CTRL__ZCLK_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 16711680,
   "mask_name": "MISC_CLK_CTRL__DFT_SMS_PG_CLK_SEL_MASK",
   "shift": 16,
   "shift_name": "MISC_CLK_CTRL__DFT_SMS_PG_CLK_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 128,
   "mm_name": "mmGCK_SMC_IND_INDEX",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 3226468776,
   "val_name": "ixTHM_CLK_CNTL"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 255,
   "mask_name": "THM_CLK_CNTL__CMON_CLK_SEL_MASK",
   "shift": 0,
   "shift_name": "THM_CLK_CNTL__CMON_CLK_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 2,
   "val_name": "0x2"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 129,
   "mm_name": "mmGCK_SMC_IND_DATA",
   "mask": 65280,
   "mask_name": "THM_CLK_CNTL__TMON_CLK_SEL_MASK",
   "shift": 8,
   "shift_name": "THM_CLK_CNTL__TMON_CLK_SEL__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 2,
   "val_name": "0x2"
  }
 ],
 "enter_baco_tbl": [
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 1,
   "mask_name": "BACO_CNTL__BACO_EN_MASK",
   "shift": 0,
   "shift_name": "BACO_CNTL__BACO_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x01"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 2,
   "mask_name": "BACO_CNTL__BACO_BCLK_OFF_MASK",
   "shift": 1,
   "shift_name": "BACO_CNTL__BACO_BCLK_OFF__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x01"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 2,
   "mask_name": "BACO_CNTL__BACO_BCLK_OFF_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 5,
   "timeout_name": "5",
   "val": 2,
   "val_name": "0x02"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 4,
   "mask_name": "BACO_CNTL__BACO_ISO_DIS_MASK",
   "shift": 2,
   "shift_name": "BACO_CNTL__BACO_ISO_DIS__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 4,
   "mask_name": "BACO_CNTL__BACO_ISO_DIS_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 5,
   "timeout_name": "5",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 128,
   "mask_name": "BACO_CNTL__BACO_ANA_ISO_DIS_MASK",
   "shift": 7,
   "shift_name": "BACO_CNTL__BACO_ANA_ISO_DIS__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 128,
   "mask_name": "BACO_CNTL__BACO_ANA_ISO_DIS_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 5,
   "timeout_name": "5",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 8,
   "mask_name": "BACO_CNTL__BACO_POWER_OFF_MASK",
   "shift": 3,
   "shift_name": "BACO_CNTL__BACO_POWER_OFF__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x01"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 8,
   "mask_name": "BACO_CNTL__BACO_POWER_OFF_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 5,
   "timeout_name": "5",
   "val": 8,
   "val_name": "0x08"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 64,
   "mask_name": "BACO_CNTL__BACO_MODE_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 4294967295,
   "timeout_name": "0xffffffff",
   "val": 64,
   "val_name": "0x40"
  }
 ],
 "exit_baco_tbl": [
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 16,
   "mask_name": "BACO_CNTL__BACO_RESET_EN_MASK",
   "shift": 4,
   "shift_name": "BACO_CNTL__BACO_RESET_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x01"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 2,
   "mask_name": "BACO_CNTL__BACO_BCLK_OFF_MASK",
   "shift": 1,
   "shift_name": "BACO_CNTL__BACO_BCLK_OFF__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 8,
   "mask_name": "BACO_CNTL__BACO_POWER_OFF_MASK",
   "shift": 3,
   "shift_name": "BACO_CNTL__BACO_POWER_OFF__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_DELAY_MS",
   "mm": 0,
   "mm_name": "0",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 20,
   "timeout_name": "20",
   "val": 0,
   "val_name": "0"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 512,
   "mask_name": "BACO_CNTL__PWRGOOD_BF_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 4294967295,
   "timeout_name": "0xffffffff",
   "val": 512,
   "val_name": "0x200"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 4,
   "mask_name": "BACO_CNTL__BACO_ISO_DIS_MASK",
   "shift": 2,
   "shift_name": "BACO_CNTL__BACO_ISO_DIS__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x01"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 7168,
   "mask_name": "BACO_CNTL__PWRGOOD_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 5,
   "timeout_name": "5",
   "val": 7168,
   "val_name": "0x1c00"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 128,
   "mask_name": "BACO_CNTL__BACO_ANA_ISO_DIS_MASK",
   "shift": 7,
   "shift_name": "BACO_CNTL__BACO_ANA_ISO_DIS__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 1,
   "val_name": "0x01"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 16,
   "mask_name": "BACO_CNTL__BACO_RESET_EN_MASK",
   "shift": 4,
   "shift_name": "BACO_CNTL__BACO_RESET_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 256,
   "mask_name": "BACO_CNTL__RCU_BIF_CONFIG_DONE_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 5,
   "timeout_name": "5",
   "val": 256,
   "val_name": "0x100"
  },
  {
   "cmd": "CMD_READMODIFYWRITE",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 1,
   "mask_name": "BACO_CNTL__BACO_EN_MASK",
   "shift": 0,
   "shift_name": "BACO_CNTL__BACO_EN__SHIFT",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0x00"
  },
  {
   "cmd": "CMD_WAITFOR",
   "mm": 5349,
   "mm_name": "mmBACO_CNTL",
   "mask": 64,
   "mask_name": "BACO_CNTL__BACO_MODE_MASK",
   "shift": 0,
   "shift_name": "0",
   "timeout": 4294967295,
   "timeout_name": "0xffffffff",
   "val": 0,
   "val_name": "0x00"
  }
 ],
 "clean_baco_tbl": [
  {
   "cmd": "CMD_WRITE",
   "mm": 1487,
   "mm_name": "mmBIOS_SCRATCH_6",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 1488,
   "mm_name": "mmBIOS_SCRATCH_7",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0"
  },
  {
   "cmd": "CMD_WRITE",
   "mm": 12372,
   "mm_name": "mmCP_PFP_UCODE_ADDR",
   "mask": 0,
   "mask_name": "0",
   "shift": 0,
   "shift_name": "0",
   "timeout": 0,
   "timeout_name": "0",
   "val": 0,
   "val_name": "0"
  }
 ]
}
""")

BACO_CNTL_OFF = 0x14e5 * 4   # mmBACO_CNTL 0x14e5, the BACO state register


def baco_state(bar):
    """smu7_baco_get_state: BACO_MODE (bit 6) nonzero means the chip is in BACO."""
    reg = bar.rd(BACO_CNTL_OFF)
    return bool(reg & 0x40), reg


def baco_engine(bar, table):
    """common_baco.c's baco_cmd_handler over one table, with the failing row
    named. WRITE: value << shift. READMODIFYWRITE: (data & ~mask) |
    (value << shift). WAITFOR: (data & mask) == value within 5000 one-ms
    sleeps. DELAY_MS: sleep(timeout)."""
    for i, row in enumerate(table):
        off = row["mm"] * 4
        cmd = row["cmd"]
        mask, shift, val = row["mask"], row["shift"], row["val"]
        if cmd == "CMD_WRITE":
            bar.wr(off, (val << shift) & 0xFFFFFFFF)
        elif cmd == "CMD_READMODIFYWRITE":
            data = bar.rd(off)
            bar.wr(off, ((data & ~mask) | ((val << shift) & 0xFFFFFFFF)) & 0xFFFFFFFF)
        elif cmd == "CMD_WAITFOR":
            deadline = time.monotonic() + 5
            ok = False
            while time.monotonic() < deadline:
                if (bar.rd(off) & mask) == val:
                    ok = True
                    break
                time.sleep(0.001)
            if not ok:
                return False, {"row": i, "cmd": cmd, "mm": "0x%04x" % row["mm"],
                               "mask": "0x%08x" % mask, "expected": "0x%x" % val,
                               "last_read": "0x%08x" % bar.rd(off)}
        elif cmd == "CMD_DELAY_MS":
            time.sleep(row["timeout"] / 1000)
        else:
            return False, {"row": i, "cmd": cmd, "error": "unknown command"}
    return True, {}


def baco_mode(dev, a, rep, step):
    """ci_baco_set_state replayed from the host, with the campaign's guards:
    the VFIO holder refusal (already done in main), the ffff hard stop in the
    finally block, and a live MMIO window requirement, because BACO drives the
    chip's clock and power state machines. Restores COMMAND and power."""
    old_ctl = dev.attr("power/control")
    old_cmd = dev.cfg_read(PCI_COMMAND, 2)
    rep["command_before"] = "0x%04x" % old_cmd
    bar = None
    code = 0
    try:
        if old_ctl != "on":
            dev.set_attr("power/control", "on")
            step("power/control set to on")
            time.sleep(0.05)
        rep["power_state_active"] = dev.attr("power_state")
        if rep["power_state_active"] not in (None, "D0"):
            rep["refused"] = "device not in D0 after power/control=on"
            return 2
        dev.cfg_write(PCI_COMMAND, 2, PCI_COMMAND_MEMORY)
        step("COMMAND = MEMORY (bus master off)")
        bar = Bar(os.path.join(dev.path, "resource5"))
        memsize = bar.rd(CONFIG_MEMSIZE)
        rep["config_memsize_before"] = "0x%08x" % memsize
        if memsize in (0x00000000, 0xFFFFFFFF):
            rep["refused"] = ("MMIO window not live (CONFIG_MEMSIZE 0x%08x); BACO "
                              "needs a working chip. The expected entry state is a "
                              "guest-initialised card." % memsize)
            return 2

        state_in, reg = baco_state(bar)
        rep["baco_state_before"] = {"in_baco": state_in,
                                    "baco_cntl": "0x%08x" % reg}
        strap = bar.rd(0x14D7 * 4)
        rep["fusestrap_px_capable"] = bool(strap & 0x2)   # smu7_get_bamaco_support's
        rep["fusestrap_cc_bif_bx"] = "0x%08x" % strap     # own hardware witness
        sentinel = bar.rd(a.scratch0)
        rep["sentinel_before"] = "0x%08x" % sentinel

        action = a.baco_action
        stage = {"enter": [("enter", "enter_baco_tbl")],
                 "exit": [("exit", "exit_baco_tbl"), ("clean", "clean_baco_tbl")],
                 "cycle": [("enter", "gpio_tbl"), ("enter", "enable_fb_req_rej_tbl"),
                           ("enter", "use_bclk_tbl"), ("enter", "turn_off_plls_tbl"),
                           ("enter", "enter_baco_tbl"),
                           ("exit", "exit_baco_tbl"),
                           ("clean", "clean_baco_tbl")]}[action]
        if state_in and action != "exit":
            rep["skipped"] = "BACO_MODE says the chip is already in BACO"
            return 0
        for kind, tname in stage:
            if kind == "exit":
                step("20 ms regulator gap before the exit sequence")
                time.sleep(0.020)
            ok, info = baco_engine(bar, BACO_TABLES[tname])
            rep["stage_" + kind] = {"table": tname, "ok": ok, **info}
            if not ok:
                rep["verdict"] = {"baco_refused": True, "failed_stage": kind,
                                  "detail": info}
                return 0
        time.sleep(0.05)
        state_after, reg = baco_state(bar)
        rep["baco_state_after"] = {"in_baco": state_after,
                                   "baco_cntl": "0x%08x" % reg}
        after = bar.rd(CONFIG_MEMSIZE)
        rep["config_memsize_after"] = "0x%08x" % after
        sentinel_after = bar.rd(a.scratch0)
        rep["sentinel_after"] = "0x%08x" % sentinel_after
        verdict = {"memsize_live_after": after not in (0x00000000, 0xFFFFFFFF),
                   "sentinel_cleared": sentinel_after != sentinel}
        if action == "cycle":
            verdict["baco_completed"] = (state_in is False and state_after is False)
        elif action == "enter":
            verdict["entered_baco"] = state_after is True
        elif action == "exit":
            verdict["left_baco"] = state_after is False
        rep["verdict"] = verdict
        return code
    except Exception as e:
        rep["error"] = "%s: %s" % (type(e).__name__, e)
        return 1
    finally:
        if bar is not None:
            try:
                bar.close()
            except Exception as e:
                rep["bar_close_error"] = str(e)
        try:
            dev.cfg_write(PCI_COMMAND, 2, old_cmd)
            step("COMMAND restored to 0x%04x" % old_cmd)
        except OSError as e:
            rep["command_restore_error"] = str(e)
        if old_ctl is not None and old_ctl != "on":
            try:
                dev.set_attr("power/control", old_ctl)
                step("power/control restored to " + old_ctl)
            except OSError as e:
                rep["power_restore_error"] = str(e)



# radeon's cik_gpu_pci_config_reset preamble (cik.c:5136), in the radeon
# legacy byte-address convention, which this campaign has live-verified as
# the BAR5 byte offset (CP_ME_CNTL 0x86D8 halted the ME in the whole-RAM
# launch; CP_RB0_BASE 0xC100 reads the ring base).
Q_CP_ME_CNTL = 0x86D8
Q_CP_ME_HALT = (1 << 28) | (1 << 26) | (1 << 24)   # ME, PFP, CE
Q_CP_MEC_CNTL = 0x8234
Q_MEC_HALTS = (1 << 30) | (1 << 28)                # ME1, ME2
Q_SDMA0_ME_CNTL = 0xD048
Q_SDMA1_ME_CNTL = 0xD848                           # + SDMA1_REGISTER_OFFSET 0x800
Q_SDMA_HALT = 1 << 0
Q_RLC_CNTL = 0xC300
Q_CP_INT_CNTL_RING0 = 0xC1A8
Q_GUI_IDLE_INTS = (1 << 19) | (1 << 20)            # CNTX_BUSY, CNTX_EMPTY
Q_GRBM_GFX_INDEX = 0x30800
Q_BROADCAST_ALL = (1 << 30) | (1 << 29) | (1 << 31)  # INSTANCE, SH, SE
Q_SELECT_ONE = (1 << 30)                            # INSTANCE_BROADCAST_WRITES
Q_RLC_SERDES_CU_MASTER_BUSY = 0xC484
Q_RLC_SERDES_NONCU_MASTER_BUSY = 0xC488
Q_NONCU_MASK = 0x0000FFFF | (1 << 16) | (1 << 17) | (1 << 18)
Q_SRBM_STATUS = 0xE50     # radeon sid.h:332, MC idle bits 12:8


def quiesce(bar, step):
    """radeon's engine-halt preamble, bounded waits throughout. Scope is the
    reviewer's list: the four engine-halt groups and the MC-idle poll."""
    bar.wr(Q_CP_ME_CNTL * 1 if False else Q_CP_ME_CNTL, Q_CP_ME_HALT)
    step("CP_ME_CNTL: ME, PFP and CE halted")
    bar.wr(Q_CP_MEC_CNTL, Q_MEC_HALTS)
    step("CP_MEC_CNTL: ME1 and ME2 halted")
    for name, off in (("SDMA0", Q_SDMA0_ME_CNTL), ("SDMA1", Q_SDMA1_ME_CNTL)):
        tmp = bar.rd(off)
        bar.wr(off, tmp | Q_SDMA_HALT)
        step("%s ME_CNTL halted (was 0x%08x)" % (name, tmp))
    bar.wr(Q_RLC_CNTL, 0)
    step("RLC_CNTL: RLC stopped")
    tmp = bar.rd(Q_CP_INT_CNTL_RING0)
    bar.wr(Q_CP_INT_CNTL_RING0, tmp & ~Q_GUI_IDLE_INTS)
    step("CP GUI idle interrupts disabled")
    # cik_wait_for_rlc_serdes: per SE and SH, wait for the CU master idle,
    # then the non-CU masters with everything selected. Hawaii: 4 SE, 2 SH
    # (the driver's own config for this ASIC family).
    busy_seen = 0
    for se in range(4):
        for sh in range(2):
            bar.wr(Q_GRBM_GFX_INDEX, Q_SELECT_ONE | (sh << 8) | (se << 16))
            for _ in range(1000):
                if bar.rd(Q_RLC_SERDES_CU_MASTER_BUSY) == 0:
                    break
                busy_seen += 1
    bar.wr(Q_GRBM_GFX_INDEX, Q_BROADCAST_ALL)
    for _ in range(1000):
        if (bar.rd(Q_RLC_SERDES_NONCU_MASTER_BUSY) & Q_NONCU_MASK) == 0:
            break
        busy_seen += 1
    bar.wr(Q_GRBM_GFX_INDEX, 0)   # the driver restores the default index
    step("RLC serdes idle (waits hit %d times)" % busy_seen)
    for _ in range(1000):
        if (bar.rd(Q_SRBM_STATUS) & 0x1F00) == 0:
            step("MC idle")
            break
    else:
        step("MC idle poll timed out (radeon warns and continues)")
    time.sleep(0.00005)   # the driver's udelay(50)



# C1: the GRBM/SRBM soft-reset registers, radeon legacy byte addresses
# (GRBM_SOFT_RESET 0x8020 is the exact address the campaign's host sample
# read live). Bits from cikd.h:1076.
S_GRBM_SOFT_RESET = 0x8020
S_SOFT_RESET_CP = 1 << 0     # all CP blocks
S_SOFT_RESET_RLC = 1 << 2
S_SOFT_RESET_GFX = 1 << 16
S_SOFT_RESET_CPF = 1 << 17   # the fetcher shared by gfx and compute
S_SOFT_RESET_CPC = 1 << 18   # MEC1/2
S_SOFT_RESET_CPG = 1 << 19   # PFP, ME, CE
S_CP_STAT = 0x8680
S_CP_CPF_STATUS = 0x821C
S_STALLED1 = 0x8674
S_STALLED2 = 0x8678
S_STALLED3 = 0x8670


def softreset_witness(bar, tag, rep):
    w = {"cp_stat": "0x%08x" % bar.rd(S_CP_STAT),
         "cpf_status": "0x%08x" % bar.rd(S_CP_CPF_STATUS),
         "stalled1": "0x%08x" % bar.rd(S_STALLED1),
         "stalled2": "0x%08x" % bar.rd(S_STALLED2),
         "stalled3": "0x%08x" % bar.rd(S_STALLED3)}
    rep[tag] = w
    return w


def softreset_mode(dev, a, rep, step):
    """C1: quiesce, GRBM soft reset over the CP family, SMC halt, and no
    config write. Restores COMMAND and power. The wedge signature clearing
    is the pre-registered witness."""
    old_ctl = dev.attr("power/control")
    old_cmd = dev.cfg_read(PCI_COMMAND, 2)
    rep["command_before"] = "0x%04x" % old_cmd
    bar = None
    code = 0
    try:
        if old_ctl != "on":
            dev.set_attr("power/control", "on")
            step("power/control set to on")
            time.sleep(0.05)
        rep["power_state_active"] = dev.attr("power_state")
        if rep["power_state_active"] not in (None, "D0"):
            rep["refused"] = "device not in D0 after power/control=on"
            return 2
        dev.cfg_write(PCI_COMMAND, 2, PCI_COMMAND_MEMORY)
        step("COMMAND = MEMORY (bus master off)")
        bar = Bar(os.path.join(dev.path, "resource5"))
        memsize = bar.rd(CONFIG_MEMSIZE)
        rep["config_memsize_before"] = "0x%08x" % memsize
        if memsize in (0x00000000, 0xFFFFFFFF):
            rep["refused"] = ("MMIO window not live (CONFIG_MEMSIZE 0x%08x); the "
                              "soft reset needs a working chip, expected on a "
                              "guest-initialised card." % memsize)
            return 2

        softreset_witness(bar, "before", rep)
        quiesce(bar, step)

        bits = (S_SOFT_RESET_CP | S_SOFT_RESET_RLC | S_SOFT_RESET_GFX |
                S_SOFT_RESET_CPF | S_SOFT_RESET_CPC | S_SOFT_RESET_CPG)
        tmp = bar.rd(S_GRBM_SOFT_RESET)
        rep["grbm_soft_reset_before"] = "0x%08x" % tmp
        bar.wr(S_GRBM_SOFT_RESET, tmp | bits)
        (void_read,) = (bar.rd(S_GRBM_SOFT_RESET),)   # the driver's read-back
        time.sleep(0.00005)                            # udelay(50)
        tmp = bar.rd(S_GRBM_SOFT_RESET)
        bar.wr(S_GRBM_SOFT_RESET, tmp & ~bits)
        rep["grbm_soft_reset_after"] = "0x%08x" % bar.rd(S_GRBM_SOFT_RESET)
        step("GRBM soft reset pulsed over the CP family (bits 0x%08x)" % bits)

        # the SMC halt the quirk's tail runs after its own reset
        bar.wr(SMC_IND_INDEX, SMC_SYSCON_RESET_CNTL)
        bar.wr(SMC_IND_DATA, bar.rd(SMC_IND_DATA) | 1)
        bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
        bar.wr(SMC_IND_DATA, bar.rd(SMC_IND_DATA) | 1)
        step("SMC reset and clock disable (MMIO only, no config write)")

        time.sleep(0.05)
        after = softreset_witness(bar, "after", rep)
        after_mem = bar.rd(CONFIG_MEMSIZE)
        rep["config_memsize_after"] = "0x%08x" % after
        rep["verdict"] = {
            "memsize_live_after": after not in (0x00000000, 0xFFFFFFFF),
            "cp_stat_cleared": after["cp_stat"] == "0x00000000",
            "cpf_busy_cleared": (int(after["cpf_status"], 16) & 0x3) == 0,
            "stalled_cleared": all(int(after["stalled%d" % i], 16) == 0
                                   for i in (1, 2, 3)),
        }
        return code
    except Exception as e:
        rep["error"] = "%s: %s" % (type(e).__name__, e)
        return 1
    finally:
        if bar is not None:
            try:
                bar.close()
            except Exception as e:
                rep["bar_close_error"] = str(e)
        try:
            dev.cfg_write(PCI_COMMAND, 2, old_cmd)
            step("COMMAND restored to 0x%04x" % old_cmd)
        except OSError as e:
            rep["command_restore_error"] = str(e)
        if old_ctl is not None and old_ctl != "on":
            try:
                dev.set_attr("power/control", old_ctl)
                step("power/control restored to " + old_ctl)
            except OSError as e:
                rep["power_restore_error"] = str(e)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["probe", "reset", "baco", "softreset"])
    ap.add_argument("--bdf", default="0000:02:00.0")
    ap.add_argument("--scratch0", type=lambda x: int(x, 0), default=0x30100,
                    help="byte offset of SCRATCH_REG0 in BAR5 (mmSCRATCH_REG0 dword "
                         "0xc040 x4 on CIK); confirm against gfx_7_0_d.h")
    ap.add_argument("--force", action="store_true",
                    help="reset even if the SMC is not running (QEMU would skip)")
    ap.add_argument("--quiesce", action="store_true",
                    help="run radeon's engine-halt preamble before the reset")
    ap.add_argument("--baco-action", choices=["cycle", "enter", "exit"],
                    default="cycle")
    ap.add_argument("--no-smc-halt", action="store_true",
                    help="skip the SMC reset + clock disable after the config reset")
    ap.add_argument("--poll-ms", type=int, default=250)
    ap.add_argument("--out", help="write the JSON report here as well as stdout")
    ap.add_argument("--sysfs-root", default="/", help=argparse.SUPPRESS)
    a = ap.parse_args()

    rep = {"tool": "hawaii_cfg_reset.py", "mode": a.mode, "bdf": a.bdf,
           "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "kernel": os.uname().release, "steps": []}

    def step(msg):
        rep["steps"].append(msg)
        print("..", msg, file=sys.stderr)

    def finish(code):
        txt = json.dumps(rep, indent=2)
        print(txt)
        if a.out:
            with open(a.out, "w") as f:
                f.write(txt + "\n")
        sys.exit(code)

    dev = Dev(a.sysfs_root, a.bdf)
    if not os.path.isdir(dev.path):
        rep["refused"] = "no such device " + dev.path
        finish(2)

    vid = dev.cfg_read(0x00, 2)
    did = dev.cfg_read(0x02, 2)
    rep["config_id_before"] = "%04x:%04x" % (vid, did)
    if vid == 0xFFFF:
        rep["refused"] = "config reads ffff: card is gone. STOP. Cold boot required."
        finish(3)
    if vid != 0x1002 or did not in HAWAII_IDS:
        rep["refused"] = "not a Hawaii GPU"
        finish(2)

    grp, targets, holders = vfio_holders(a.sysfs_root, dev)
    rep["iommu_group"] = grp
    rep["driver"] = os.path.basename(os.readlink(os.path.join(dev.path, "driver"))) \
        if os.path.islink(os.path.join(dev.path, "driver")) else None
    rep["reset_method"] = dev.attr("reset_method")
    if holders:
        rep["refused"] = "VFIO device is open: " + "; ".join(holders)
        finish(2)

    old_ctl = dev.attr("power/control")
    rep["power_control_before"] = old_ctl
    rep["power_state_before"] = dev.attr("power_state")
    old_cmd = dev.cfg_read(PCI_COMMAND, 2)
    rep["command_before"] = "0x%04x" % old_cmd

    offs = {"scratch_reg0": a.scratch0}
    bar = None
    code = 0
    try:
        if old_ctl is not None and old_ctl != "on":
            dev.set_attr("power/control", "on")
            step("power/control set to on")
            time.sleep(0.05)
        rep["power_state_active"] = dev.attr("power_state")
        if rep["power_state_active"] not in (None, "D0"):
            rep["refused"] = "device not in D0 after power/control=on"
            code = 2
            return

        dev.cfg_write(PCI_COMMAND, 2, PCI_COMMAND_MEMORY)  # memory only, as QEMU
        step("COMMAND = MEMORY (bus master off)")
        bar = Bar(os.path.join(dev.path, "resource5"))
        rep["bar5_size"] = hex(bar.size)
        if a.scratch0 + 4 > bar.size:
            rep["refused"] = "scratch0 offset outside BAR5"
            code = 2
            return

        before = snapshot(bar, offs)
        rep["fusestrap_px_capable"] = bool(bar.rd(0x14D7 * 4) & 0x2)
        rep["fusestrap_cc_bif_bx"] = "0x%08x" % bar.rd(0x14D7 * 4)
        rep["before"] = hexify(before)
        if before["config_memsize"] == 0xFFFFFFFF:
            step("BAR5 reads 0xffffffff before any reset: MMIO not decoding")
        if a.mode == "probe":
            return

        if a.mode == "softreset":
            scode = softreset_mode(dev, a, rep, step)
            rep["softreset_note"] = ("C1 draft: quiesce + GRBM soft reset + SMC halt, "
                                     "no config write; unrun")
            finish(scode)
        if a.mode == "baco":
            bcode = baco_mode(dev, a, rep, step)
            rep["baco_mode_note"] = ("engine port of common_baco.c; tables "
                                     "resolved offline; not yet run on hardware")
            finish(bcode)
        if not before["smc_running"] and not a.force:
            rep["skipped"] = "SMC not running; QEMU would skip (vfio_quirk_ati_bonaire_reset_no_smc). Use --force to test the reset anyway."
            return

        if a.quiesce:
            quiesce(bar, step)
        bar.wr(a.scratch0, SENTINEL)
        rep["sentinel_readback"] = "0x%08x" % bar.rd(a.scratch0)

        # GFX-only scope toggle, as vfio_radeon_set_gfx_only_reset
        fuse = bar.smc_rd(FUSE_IDX)
        misc = bar.smc_rd(MISC_IDX)
        rep["fuse"] = "0x%08x" % fuse
        rep["misc"] = "0x%08x" % misc
        # QEMU: bool a = misc & 2; bool b = fuse & 64; toggle when a == b
        a_bit, b_bit = bool(misc & 2), bool(fuse & 64)
        if a_bit == b_bit:
            bar.wr(SMC_IND_DATA, misc ^ 2)
            bar.rd(SMC_IND_DATA)
            step("gfx-only scope toggled (misc ^= 2)")
        else:
            step("gfx-only scope left as is (a != b)")
        rep["gfx_only_a_b"] = [a_bit, b_bit]

        t0 = now_ns()
        n = dev.cfg_write(CFG_RESET_OFF, 4, RESET_MAGIC)
        rep["cfg_write_ret"] = n
        step("wrote 0x39d5e86b @ cfg 0x7c (ret=%d)" % n)

        # no-sleep poll: record the whole trace shape
        first = None
        ff_count = 0
        first_ff_ns = None
        first_ok_after_ff_ns = None
        reads = 0
        deadline = t0 + a.poll_ms * 1_000_000
        while True:
            v = bar.rd(CONFIG_MEMSIZE)
            t = now_ns()
            reads += 1
            if first is None:
                first = v
                rep["first_poll_ns"] = t - t0
            if v == 0xFFFFFFFF:
                ff_count += 1
                if first_ff_ns is None:
                    first_ff_ns = t - t0
            elif first_ff_ns is not None and first_ok_after_ff_ns is None:
                first_ok_after_ff_ns = t - t0
                break
            if t > deadline:
                break
        rep["poll"] = {"reads": reads, "first_value": "0x%08x" % first,
                       "ffffffff_reads": ff_count, "first_ff_ns": first_ff_ns,
                       "recovered_ns": first_ok_after_ff_ns,
                       "timed_out_in_ff": first_ff_ns is not None and first_ok_after_ff_ns is None}

        after_reset = snapshot(bar, offs)
        rep["after_cfg_reset"] = hexify(after_reset)

        if not a.no_smc_halt:
            bar.wr(SMC_IND_INDEX, SMC_SYSCON_RESET_CNTL)
            bar.wr(SMC_IND_DATA, bar.rd(SMC_IND_DATA) | 1)
            bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
            bar.wr(SMC_IND_DATA, bar.rd(SMC_IND_DATA) | 1)
            step("SMC reset + SMC clock disable")
            rep["after_smc_halt"] = hexify(snapshot(bar, offs))

        blip = ff_count > 0
        sentinel_cleared = after_reset["scratch_reg0"] != SENTINEL
        rep["verdict"] = {
            "reset_acted": blip or sentinel_cleared,
            "ffffffff_window_seen": blip,
            "sentinel_cleared": sentinel_cleared,
            "smc_running_before": before["smc_running"],
            "smc_running_end": rep.get("after_smc_halt", rep["after_cfg_reset"])["smc_running"],
        }
    except Exception as e:  # report, then restore
        rep["error"] = "%s: %s" % (type(e).__name__, e)
        code = 1
    finally:
        if bar is not None:
            try:
                bar.close()
            except Exception as e:
                rep["bar_close_error"] = str(e)
        try:
            dev.cfg_write(PCI_COMMAND, 2, old_cmd)
            step("COMMAND restored to 0x%04x" % old_cmd)
        except OSError as e:
            rep["command_restore_error"] = str(e)
        if old_ctl is not None and old_ctl != "on":
            try:
                dev.set_attr("power/control", old_ctl)
                step("power/control restored to " + old_ctl)
            except OSError as e:
                rep["power_restore_error"] = str(e)
        vid2 = dev.cfg_read(0x00, 2)
        did2 = dev.cfg_read(0x02, 2)
        rep["config_id_after"] = "%04x:%04x" % (vid2, did2)
        if vid2 == 0xFFFF:
            rep["STOP"] = "config reads ffff after the run. Do nothing else. Cold boot."
            code = 3
        finish(code)


if __name__ == "__main__":
    main()
