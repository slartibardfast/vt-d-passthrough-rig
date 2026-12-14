#!/usr/bin/env python3
"""
hawaii_cfg_reset.py (v2) - host-side reset and state-fingerprint tool for a
Hawaii GPU behind vfio-pci. Stdlib only. Run as root on the host with NO
process holding the device's VFIO group/cdev open (refuses otherwise).

Hardware modes (touch the card):
  probe    read-only witnesses: identity, power, CONFIG_MEMSIZE, SMC state and
           the fuse strap. With BAR5 not live the SMC and strap reads are
           skipped, because both write the SMC index register.
  reset    the PCI config reset, 0x39d5e86b at 0x7c, in one of two sequences.
           --scope gfx (default) is QEMU's vfio_radeon_reset: it needs a live
           BAR5 and the SMC's three fields. A clock that is off is refused
           outright unless --allow-clock-off names X1n's control (--force does
           not override it: no fetch is running to see the write, and smc-start
           is the way to turn the clock on). A clock on
           with every program-counter sample in the boot ROM range is what QEMU
           skips; --force runs the write then and records forced_over. It flips
           the GFX-only bit when misc bit 1 equals fuse bit 6, writes
           the magic, polls CONFIG_MEMSIZE, and then always resets the SMC
           and disables its clock. --rst-mode says what happens to that scope bit
           instead: keep is the rule just described and leaves the toggled value;
           set and clear write bit 1 to 1 or 0 without comparing the fuse, and the
           value found before the write is put back after the poll, with
           misc_at_write and misc_restored recorded around it. Immediately before
           the magic, the scope guard reads RCU_MISC_CTRL and CC_RCU_FUSES and
           refuses unless the write's scope is GFX; only an explicit --rst-mode
           clear may write at whole-GPU scope, and scope_at_write is recorded in
           every report. --scope full is amdgpu's
           cik_asic_pci_config_reset: the magic and the poll, nothing else.
           No SMC running check, no flip, no SMC halt (--smc-halt adds the halt);
           the scope guard still reads the two registers, so a dead path refuses
           before the write rather than writing at an unproven scope. --quiesce runs radeon's
           engine-halt preamble first (cik.c:5136). --mc-stop adds radeon's
           evergreen_mc_stop pair after those halts and before the write, BIF_FB_EN
           to 0 then MC_SHARED_BLACKOUT_CNTL bit 0, each read back; it requires
           --quiesce, because the order is the property. --pc-trace surrounds the write
           with counter samples (5 ms before, 500 ms after, and 50 ms after the halt
           when one is planned); the poll inside is the untraced one and the trace
           reports its milliseconds since the write. A traced reset holds longer
           before its halt than the sequence the campaign has proven, and the report
           says so. Trial rows only; the acceptance path stays untraced. An all-ones
           sample inside a trace is recorded as data (range dead), not refused, and
           the planned halt and restores still run.
  softreset  MMIO only, no config write: the quiesce preamble, then radeon's
           GRBM soft reset over the CP family (CP, RLC, GFX, CPF, CPC, CPG at
           0x8020) and its SRBM soft reset over the DMA engines (bits 20 and
           6 at 0xE60), then the SMC halt. This is what a firmware hook could
           run. --srbm-extra ORs one added named SRBM_SOFT_RESET bit over the
           DMA pair (the rescue ladder of 2026-12-03: MC 0x800, HDP 0x200,
           ROM 0x4000, SMU 0x10000, BIF 0x2; one per trial; an unnamed bit is
           refused). The wedge signature (CP_STAT, CPF_STATUS and the three
           STALLED_STAT registers) is read before and after.
  baco     the kernel's own BACO reset for Hawaii (ci_baco.c), replayed from
           the host: enter runs the gpio, fb_req_rej, use_bclk, turn_off_plls
           and enter tables; exit waits 20 ms and runs exit_baco_tbl then
           clean_baco_tbl; the default action "cycle" runs enter then exit,
           which is what amdgpu's BACO reset does. Every register goes through
           BAR5 at mm index times four. Every WAITFOR is bounded to 5 s and a
           failing row is named. FUSESTRAP0 and BACO_CNTL are read before and
           after. Needs a live BAR5, because BACO drives the chip's clock and
           power state machines.
  snap     fingerprint every tier 1 register in --regs, the tier 2 ones too with --tier2,
           and with --mark, writes the sentinel of each register that declares one
           and reads it back. Tier 2 readings are recorded apart, as regs_tier2. An
           entry's tier is declared in the file and an entry without one is refused.
           The SMC and PCIE index windows are left as they were found, and a snap
           that finds AUTO_INCREMENT_IND_0 set says so: the indirect values of such
           a snap name the wrong registers.
  unmark   for every register marked in --pre: if it still holds its
           sentinel, write the original value back. ALWAYS run after the
           post-reset snap, so leftover sentinels never reach the next boot.
  mirror-probe  the advisor's item 7 (notes of 2026-12-03): does an MMIO write
           reach config space through the card's config mirror? Reads the
           mirror witness (MMIO 0x4000/0x4058/0x407C against config
           0x00/0x58/0x7c), sets MM_WR_TO_CFG_EN (MM_CFGREGS_CNTL bit 3),
           writes a harmless dword through MMIO 0x403C with only the
           Interrupt Line byte changed, reads config 0x3c back, restores the
           dword through the same path and clears the enable bit. Reads only
           otherwise; the write is one byte of Interrupt Line, a field the
           assigned guest sets itself.
  mirror-reset  only meaningful when the probe delivered: sets
           MM_WR_TO_CFG_EN, writes 0x39d5e86b through MMIO 0x407C (config
           0x7c), polls CONFIG_MEMSIZE as the reset does, reads config 0x7c
           back and clears the enable bit. The SMC guard is the gfx scope's:
           it refuses a stopped clock and skips the boot-ROM range unless
           --force; the scope guard also runs before the mirror write and
           refuses an unproven or whole-GPU scope. Depth is
           judged by snap/diff around the trial, as for every rung.
  mirror-write  the write side of the mirror, with the function selector
           set explicitly (the pre-registration of 2026-12-03, trial B):
           writes MM_CFGREGS_CNTL 0x8 (MM_WR_TO_CFG_EN set, MM_CFG_FUNC_SEL
           written 0) and reads the CNTL back at once, then repeats the
           Interrupt Line write through MMIO 0x403C as a dword, a halfword
           and a byte, each with a config readback and an MMIO readback at
           the written width, then restores the IL dword and the CNTL and
           verifies both from both sides.
  smc-halt  vfio_radeon_reset's tail alone: reads the SMC's indirect reset
           and clock registers, runs the halt (SMC_SYSCON_RESET_CNTL |= 1,
           then SMC_SYSCON_CLOCK_CNTL_0 |= 1, MMIO only, no config write),
           and reads the SMC state before and after. The order trial's
           first step (the pre-registration of 2026-12-03, trial C).
  smc-start  the two drivers' start order and nothing else: clear the clock disable
           bit in SMC_SYSCON_CLOCK_CNTL_0, read it back, release the reset bit in
           SMC_SYSCON_RESET_CNTL, read it back, then trace the program counter for
           --ms milliseconds. A bit that stays set is a refusal, and the reading
           taken up to that point is in the report. No write goes to SMC SRAM: the
           jump instruction a driver programs first (ci_program_jump_on_start) is
           outside the whitelist, so what a released SMC fetches is observed here,
           not chosen. FIRMWARE_FLAGS bit 0 is recorded rather than waited on.
  pc-trace   read-only: sample SMC_PC_C every 1 ms for --ms milliseconds on absolute
           deadlines, stamp each sample with its offset and the wall clock, classify
           the range (firmware, rom, stuck, mixed, dead) and say whether the counter
           moves. An all-ones sample is data, not a refusal: a dead index is recorded
           and sampling continues. With --out the same samples go to a CSV beside the
           JSON, t_ms then pc.

Offline mode (no hardware):
  diff     --fresh F --dirty D --after A: per-register and per-domain verdict
           of what a reset cleared. D is the marked pre-reset snap of the trial.
           When both sides are wide snaps, the tier 2 readings are judged the same
           way and the ones that moved are listed as tier2_changed: that list is the
           candidate set for promotion, and promotion is a committed edit of the
           entry's tier, never a runtime choice.

Every hardware mode: forces D0 via power/control=on, sets COMMAND=MEMORY,
restores both, refuses on ffff identity, and refuses MMIO writes when the BIF
path is dead (BIF_RESET_EN reads 0xffffffff or 0). CONFIG_MEMSIZE is recorded
beside it as the posting witness, and the two are compared and reported as
posted_agrees without gating, because an unposted card has a live path. Every
config write passes the scope guard first; a dead path refuses before the write
rather than writing at an unproven scope. Exit: 0 ran, 1 error, 2 refused,
3 card shows ffff.

Sequences and index values follow QEMU hw/vfio/pci-quirks.c at pristine
11.1.3 (vfio_radeon_reset, vfio_radeon_smc_is_running,
vfio_radeon_set_gfx_only_reset), amdgpu cik.c (cik_asic_pci_config_reset),
radeon cik.c (cik_gpu_pci_config_reset, cik_gpu_soft_reset), and amdgpu
ci_baco.c and common_baco.c.
"""
import argparse
import ctypes
import hashlib
import struct
import json
import mmap
import os
import sys
import time

RESET_MAGIC = 0x39D5E86B
CFG_RESET_OFF = 0x7C
PCI_COMMAND = 0x04
PCI_COMMAND_MEMORY = 0x0002

# BAR5 byte offsets
CONFIG_MEMSIZE = 0x5428        # bif_4_1_d.h mmCONFIG_MEMSIZE 0x150a x4
BIF_RESET_EN = 0x5208          # bif_4_1_d.h:916 mmBIF_RESET_EN 0x1482 x4
BIOS_SCRATCH_7 = 0x1740        # bif_4_1_d.h mmBIOS_SCRATCH_7 0x5d0 x4
BIF_FB_EN = 0x5490             # bif_4_1_d.h mmBIF_FB_EN 0x1524 x4
MC_SHARED_BLACKOUT_CNTL = 0x20AC   # cikd.h:610, already a byte address; gmc_7_1_d.h mm 0x82b x4
MC_SEQ_SUP_CNTL = 0x28C8       # cikd.h:664; gmc_7_1_d.h mmMC_SEQ_SUP_CNTL 0xa32 x4; RUN is bit 0
ASIC_INIT_COMPLETE = 1 << 9    # the VBIOS sets it when posting ends
SMC_IND_INDEX = 0x200
SMC_IND_DATA = 0x204
PCIE_INDEX = 0x38              # radeon cikd.h:419, already a byte address
PCIE_DATA = 0x3C               # radeon cikd.h:420
SMC_IND_ACCESS_CNTL = 0x240    # smu_7_0_0_d.h:89 mmSMC_IND_ACCESS_CNTL 0x90 x4
AUTO_INCREMENT_IND_0 = 1       # smu_7_0_0_sh_mask.h:343; radeon clears it for single
                               # accesses (ci_smc.c:42) and sets it for a burst (ci_smc.c:230)
FUSESTRAP0 = 0x535C        # mmCC_BIF_BX_FUSESTRAP0 0x14d7 x4
BACO_CNTL = 0x5394         # mmBACO_CNTL 0x14e5 x4
BACO_MODE = 0x40           # mmBACO_CNTL bit 6, smu7_baco_get_state's test

# the config-space mirror (the advisor's notes of 2026-12-03, item 7)
MM_CFGREGS_CNTL = 0x544C   # mmMM_CFGREGS_CNTL 0x1513 x4: MM_CFG_FUNC_SEL bits 2:0,
                           # MM_WR_TO_CFG_EN bit 3
MM_WR_TO_CFG_EN = 1 << 3
MM_MIRROR_BASE = 0x4000    # MMIO 0x4000+n maps config offset n while the mirror exists

# SMC indirect indices, as QEMU uses them
SMC_SYSCON_RESET_CNTL = 0x80000000
SMC_SYSCON_CLOCK_CNTL_0 = 0x80000004
SMC_PC_C = 0x80000370
SMC_FIRMWARE_PC = 0x20100      # the bottom of the SMC's SRAM: below it the chip fetches its ROM
SMC_PC_SAMPLES = 8             # back-to-back data reads over one index write, about 30 us
FUSE_IDX = 0xC00C0000
MISC_IDX = 0xC0000010
SMC_FIRMWARE_FLAGS_IDX = 0x3F800   # smu_7_0_0_d.h:491 ixFIRMWARE_FLAGS, INTERRUPTS_ENABLED bit 0

HAWAII_IDS = {0x67A0, 0x67A1, 0x67A2, 0x67A8, 0x67A9, 0x67AA,
              0x67B0, 0x67B1, 0x67B8, 0x67B9, 0x67BA, 0x67BE}

# radeon's engine-halt preamble (cik.c:5136), in radeon's byte addresses,
# live-verified as BAR5 byte offsets by this campaign (CP_ME_CNTL 0x86D8).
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
Q_SRBM_STATUS = 0xE50     # MC idle bits 12:8

# radeon's soft-reset registers, byte addresses (cikd.h:1075, sid.h:342)
S_GRBM_SOFT_RESET = 0x8020
S_GRBM_BITS = ((1 << 0) |     # all CP blocks
               (1 << 2) |     # RLC
               (1 << 16) |    # GFX
               (1 << 17) |    # CPF, the fetcher shared by gfx and compute
               (1 << 18) |    # CPC, MEC1 and MEC2
               (1 << 19))     # CPG, PFP, ME and CE
S_SRBM_SOFT_RESET = 0xE60
S_SRBM_BITS = (1 << 20) | (1 << 6)     # DMA and DMA1
# The named SRBM_SOFT_RESET bits (radeon cikd.h:466, plus SMU bit 16, which
# only the amdgpu oss headers name). --srbm-extra refuses anything outside
# this set, so a typo cannot pulse an unnamed bit.
NAMED_SRBM_BITS = ((1 << 1) |   # BIF
                   (1 << 4) |   # R0PLL
                   (1 << 5) |   # DC
                   (1 << 8) |   # GRBM
                   (1 << 9) |   # HDP
                   (1 << 10) |  # IH
                   (1 << 11) |  # MC
                   (1 << 14) |  # ROM
                   (1 << 15) |  # SEM
                   (1 << 16) |  # SMU, amdgpu headers only
                   (1 << 17) |  # VMC
                   (1 << 21) |  # TST
                   (1 << 22) |  # REGBB
                   (1 << 23) |  # ORB
                   (1 << 24))   # VCE
# Every named SRBM_SOFT_RESET bit, from radeon cikd.h:466 to 481 and sid.h:343 to
# 356. A mask that passes the refusal above is therefore fully nameable, and the
# pulse line names every bit in it, not just one.
SRBM_BIT_NAMES = {1 << 1: "BIF", 1 << 4: "R0PLL", 1 << 5: "DC", 1 << 6: "SDMA1 (DMA1)",
                  1 << 8: "GRBM", 1 << 9: "HDP", 1 << 10: "IH", 1 << 11: "MC",
                  1 << 14: "ROM", 1 << 15: "SEM", 1 << 16: "SMU", 1 << 17: "VMC",
                  1 << 20: "SDMA (DMA)", 1 << 21: "TST", 1 << 22: "REGBB", 1 << 23: "ORB",
                  1 << 24: "VCE"}


def srbm_bit_names(mask):
    """The names of every bit in an already-validated SRBM_SOFT_RESET mask."""
    return [name for bit, name in sorted(SRBM_BIT_NAMES.items()) if mask & bit]

# the wedge signature, byte addresses
S_CP_STAT = 0x8680
S_CP_CPF_STATUS = 0x821C
S_STALLED1 = 0x8674
S_STALLED2 = 0x8678
S_STALLED3 = 0x8670

BACO_WAIT_S = 5

# the traced reset's three windows: 5 ms of counter samples before the write, 500 ms
# after it, and 50 ms after the halt when one is planned
PRE_TRACE_MS = 5
POST_CFG_TRACE_MS = 500
POST_HALT_TRACE_MS = 50


def hx(v):
    return "0x%08x" % v


def ival(x):
    return x if isinstance(x, int) else int(x, 0)


class Refused(Exception):
    pass


class CardGone(Exception):
    pass


class Dev:
    def __init__(self, root, bdf):
        self.path = os.path.join(root, "sys/bus/pci/devices", bdf)

    def attr(self, name):
        try:
            with open(os.path.join(self.path, name)) as f:
                return f.read().strip()
        except OSError:
            return None

    def set_attr(self, name, value):
        with open(os.path.join(self.path, name), "w") as f:
            f.write(value)

    def driver(self):
        try:
            return os.path.basename(os.readlink(os.path.join(self.path, "driver")))
        except OSError:
            return None

    def cfg(self, off, size):
        fd = os.open(os.path.join(self.path, "config"), os.O_RDONLY)
        try:
            b = os.pread(fd, size, off)
        finally:
            os.close(fd)
        if len(b) != size:
            raise OSError("short config read at 0x%x" % off)
        return int.from_bytes(b, "little")

    def cfg_bytes(self, n=256):
        fd = os.open(os.path.join(self.path, "config"), os.O_RDONLY)
        try:
            return os.pread(fd, n, 0)
        finally:
            os.close(fd)

    def cfg_write(self, off, size, val):
        fd = os.open(os.path.join(self.path, "config"), os.O_WRONLY)
        try:
            return os.pwrite(fd, val.to_bytes(size, "little"), off)
        finally:
            os.close(fd)


# A BAR read while the device is not decoding memory cycles returns 0xffffffff at every offset, which is
# the same picture a dead card gives. On 2026-12-05 that cost a session: vfio's reset recovery dropped the
# enable reference, the host read an undecoded BAR, and the readings were taken for a dead device while the
# only wrong thing was the host's own state. The remedy is three commands and it needs the device's driver
# unbound, so it is spelled out rather than summarised.
DECODE_REMEDY = """the device does not decode memory cycles, so BAR reads return 0xffffffff at every offset.
That is the disabled state, not a dead card. Restore it with these three commands:
  echo {bdf} > /sys/bus/pci/drivers/vfio-pci/unbind
  echo 1 > /sys/bus/pci/devices/{bdf}/enable
  echo {bdf} > /sys/bus/pci/drivers/vfio-pci/bind
Then read the device again, and check `cat /sys/bus/pci/devices/{bdf}/enable` reads a positive count."""


def require_memory_decode(resource_path):
    """Refuse to read a BAR the device is not decoding, naming the state and the commands that clear it.

    Reads of an undecoded BAR are all-ones, and all-ones is this campaign's dead-card signature, so the two
    must not be allowed to look alike. The config file next to the resource carries the command register;
    when it cannot be read the check stands down rather than refusing a device it cannot judge.
    """
    dev_dir = os.path.dirname(resource_path)
    try:
        with open(os.path.join(dev_dir, "config"), "rb") as f:
            header = f.read(6)
        cmd = int.from_bytes(header[4:6], "little")
    except OSError:
        return
    if not cmd & 0x2:
        raise Refused(DECODE_REMEDY.format(bdf=os.path.basename(dev_dir)))


class Bar:
    def __init__(self, path):
        require_memory_decode(path)
        self.size = os.path.getsize(path)
        self.fd = os.open(path, os.O_RDWR | os.O_SYNC)
        self.mm = mmap.mmap(self.fd, self.size, mmap.MAP_SHARED,
                            mmap.PROT_READ | mmap.PROT_WRITE)

    def rd(self, off):
        # a 32-bit load through a ctypes view; the temporary is released at once
        return ctypes.c_uint32.from_buffer(self.mm, off).value

    def wr(self, off, val):
        ctypes.c_uint32.from_buffer(self.mm, off).value = val & 0xFFFFFFFF

    def smc_rd(self, idx):
        self.wr(SMC_IND_INDEX, idx)
        return self.rd(SMC_IND_DATA)

    def pcie_rd(self, idx):
        """A read of the PCIE block through its index pair (radeon's PCIE_INDEX
        0x38 and PCIE_DATA 0x3C, cikd.h:419 and 420), with the index left exactly
        as found: a snap must not strand the card on a strap index."""
        saved = self.rd(PCIE_INDEX)
        self.wr(PCIE_INDEX, idx)
        val = self.rd(PCIE_DATA)
        self.wr(PCIE_INDEX, saved)
        return val

    def close(self):
        self.mm.close()
        os.close(self.fd)

    def rd16(self, off):
        return ctypes.c_uint16.from_buffer(self.mm, off).value

    def wr16(self, off, val):
        ctypes.c_uint16.from_buffer(self.mm, off).value = val & 0xFFFF

    def rd8(self, off):
        return ctypes.c_uint8.from_buffer(self.mm, off).value

    def wr8(self, off, val):
        ctypes.c_uint8.from_buffer(self.mm, off).value = val & 0xFF


def vfio_holders(root, dev):
    try:
        grp = os.path.basename(os.readlink(os.path.join(dev.path, "iommu_group")))
    except OSError:
        grp = None
    targets = set()
    if grp:
        targets.add("/dev/vfio/" + grp)
    vdir = os.path.join(dev.path, "vfio-dev")
    if os.path.isdir(vdir):
        for n in os.listdir(vdir):
            targets.add("/dev/vfio/devices/" + n)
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
                hits.append("%s -> %s" % (pid, t))
    return grp, hits


def step(rep, msg):
    rep["steps"].append(msg)
    print("..", msg, file=sys.stderr)


def smc_state(bar):
    """The SMC's state in three fields, read with the fewest index writes that
    still show movement: the clock register once, then the program counter eight
    times back to back over the one index write (~30 us, so no mode's timing
    changes). smc_clock_on is SMC_SYSCON_CLOCK_CNTL_0 bit 0 clear. smc_firmware
    says every sample was at or above 0x20100, the bottom of the SMC's SRAM:
    below that the chip is fetching from its boot ROM. smc_pc_moving says the
    samples differ, which is the fetch alive. smc_running, the compound QEMU's
    quirk tests, stays beside them: clock on and firmware. The range is recorded
    because the 1 ms trace, not this reading, is the evidence."""
    clk = bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0)
    bar.wr(SMC_IND_INDEX, SMC_PC_C)
    pcs = [bar.rd(SMC_IND_DATA) for _ in range(SMC_PC_SAMPLES)]
    low, high = min(pcs), max(pcs)
    # An all-ones clock read is the indirect path answering nothing, not a state
    # of the SMC: the derived fields say "not observed" rather than reading the
    # ones as a clock and a firmware fetch.
    dead = clk == 0xFFFFFFFF
    return {"smc_clock_cntl_0": hx(clk), "smc_pc_c": hx(pcs[-1]),
            "smc_pc_samples": [hx(v) for v in pcs],
            "smc_pc_low": hx(low), "smc_pc_high": hx(high),
            "smc_dead_index": dead,
            "smc_clock_on": (not (clk & 1)) if not dead else None,
            "smc_firmware": (low >= SMC_FIRMWARE_PC) if not dead else None,
            "smc_pc_moving": (low != high) if not dead else None,
            "smc_running": ((not (clk & 1)) and low >= SMC_FIRMWARE_PC) if not dead else None}


def smc_guard(bar, rep, force, allow_clock_off=False):
    """The SMC gate for a mode that delivers the config reset: QEMU's own test,
    stated in the three fields. A clock that is off is a refusal, not a skip:
    --force cannot make a halted SMC fetch anything, and smc-start is the way to
    turn it on. The one exception is --allow-clock-off, X1n's registered control:
    the SMC was halted before the write, so the clock is off by construction and
    the write asks what the magic does without a fetch. A clock on with every
    sample in the ROM range is what QEMU skips; --force runs the write anyway and
    the report names what it overrode. Returns the reading, or None when the mode
    is to skip.

    Shared by the gfx scope and the mirror reset, which have the same guard."""
    state = smc_state(bar)
    rep["before"] = state
    if state["smc_dead_index"]:
        raise Refused(SMC_INDEX_DEAD)
    if not state["smc_clock_on"]:
        if not allow_clock_off:
            raise Refused("the SMC clock is off (SMC_SYSCON_CLOCK_CNTL_0 bit 0 set, PC %s): the config "
                          "reset would find no fetch running. smc-start turns the clock on and "
                          "releases the reset; --allow-clock-off is X1n's explicit control."
                          % state["smc_pc_c"])
        rep["forced_over"] = "smc_clock_off"
        rep["clock_off_overridden"] = True
        return state
    if not state["smc_firmware"]:
        if not force:
            rep["skipped"] = ("the SMC clock runs but every program-counter sample is below 0x20100 "
                              "(%s), so the chip is fetching its boot ROM, not firmware: QEMU would "
                              "skip (vfio_quirk_ati_bonaire_reset_no_smc). --force to test anyway."
                              % state["smc_pc_c"])
            return None
        rep["forced_over"] = "smc_firmware"
    return state


def guard_scope(bar, rep, allow_full=False):
    """The scope witness immediately before the 0x7c write: the re-review's hard
    check. Reads RCU_MISC_CTRL and CC_RCU_FUSES, records the value the write would
    use, and refuses unless the scope is GFX (bit 1 of misc differs from bit 6 of
    the fuse). The one exception is an explicit --rst-mode clear, X5's parked
    whole-GPU row, which the caller passes as allow_full. An all-ones read is a
    dead index, not a scope: the guard refuses rather than inventing a value."""
    fuse = bar.smc_rd(FUSE_IDX)
    misc = bar.smc_rd(MISC_IDX)
    rep["fuse_at_write"], rep["misc_at_write"] = hx(fuse), hx(misc)
    rep.setdefault("fuse", hx(fuse))
    rep.setdefault("misc_before", hx(misc))
    if fuse == 0xFFFFFFFF or misc == 0xFFFFFFFF:
        rep["scope_at_write"] = "dead-index"
        raise Refused("the scope registers read 0xffffffff (fuse %s, misc %s): the SMC index "
                      "path answers nothing, so the scope at the config write cannot be proven. "
                      "No config byte was written." % (hx(fuse), hx(misc)))
    a_b, b_b = bool(misc & 2), bool(fuse & 64)
    scope = "gfx" if a_b != b_b else "full"
    rep["scope_at_write"] = scope
    rep.setdefault("gfx_only_a_b", [a_b, b_b])
    if scope != "gfx" and not allow_full:
        raise Refused("the scope at the config write is %s (RCU_MISC_CTRL bit 1 %s, "
                      "CC_RCU_FUSES bit 6 %s): the magic would be written at whole-GPU scope, "
                      "which is X5's parked row and needs an explicit --rst-mode clear. No "
                      "config byte was written." % (scope, a_b, b_b))
    return scope


def smc_halt(bar):
    """vfio_radeon_reset's tail: reset the SMC, then disable its clock."""
    bar.wr(SMC_IND_INDEX, SMC_SYSCON_RESET_CNTL)
    bar.wr(SMC_IND_DATA, bar.rd(SMC_IND_DATA) | 1)
    bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
    bar.wr(SMC_IND_DATA, bar.rd(SMC_IND_DATA) | 1)


def smc_start(bar, rep):
    """Both drivers' start order, and only that: clear the clock disable bit, then
    release the reset bit (radeon ci_dpm.c:1760 and 1761; amdgpu ci_smumgr.c:1909 and
    1911). Neither driver's first step is ported, because it is a write to SMC SRAM:
    ci_program_jump_on_start puts a jump at SRAM 0, and SRAM is outside the whitelist.
    So what a released SMC fetches here is an observation, not a choice, and that is
    the trial. Each write is read back, and a bit that stays set is a refusal.

    Shared by the smc-start mode and by a reset that must turn the clock on first."""
    clk = bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0)
    rst = bar.smc_rd(SMC_SYSCON_RESET_CNTL)
    rep["clock_cntl_before"], rep["reset_cntl_before"] = hx(clk), hx(rst)
    bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
    bar.wr(SMC_IND_DATA, clk & ~1)
    back = bar.rd(SMC_IND_DATA)
    if back & 1:
        rep["clock_cntl_readback"] = hx(back)
        rep["smc_after_attempt"] = smc_state(bar)
        raise Refused("the SMC clock disable bit is still set after the write (read back %s): the "
                      "clock is not ours to turn on. Nothing else was written." % hx(back))
    rep["clock_cntl_readback"] = hx(back)
    step(rep, "clock enable: %s written, reads back %s" % (hx(clk & ~1), hx(back)))
    bar.wr(SMC_IND_INDEX, SMC_SYSCON_RESET_CNTL)
    bar.wr(SMC_IND_DATA, rst & ~1)
    back = bar.rd(SMC_IND_DATA)
    rep["reset_cntl_readback"] = hx(back)
    rep["smc_after_attempt"] = smc_state(bar)
    if back & 1:
        raise Refused("the SMC reset bit is still set after the write (read back %s). Stopping here, "
                      "as this does, leaves the clock on and the SMC in reset; the post reading "
                      "records that state." % hx(back))
    step(rep, "reset release: %s written, reads back %s" % (hx(rst & ~1), hx(back)))


SMC_INDEX_DEAD = ("SMC_SYSCON_CLOCK_CNTL_0 reads 0xffffffff: the indirect path answers nothing, "
                  "so an SMC reading or a start would be a fiction. The card is read through its "
                  "MMIO witnesses instead; nothing was written.")


def smc_index_or_die(bar):
    """Refuse before any write or trace when the SMC indirect path itself is dead:
    an all-ones read is not a state of the SMC, it is the path answering nothing."""
    if bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0) == 0xFFFFFFFF:
        raise Refused(SMC_INDEX_DEAD)


def pc_range(pcs):
    """What a set of program-counter samples says the chip is doing: fetching its SRAM
    firmware, fetching its boot ROM, holding still, crossing between them, or answering
    with an all-ones read that is the index path and not a counter value."""
    if all(p == 0xFFFFFFFF for p in pcs):
        return "dead"
    if min(pcs) == max(pcs):
        return "stuck"
    if all(p >= SMC_FIRMWARE_PC for p in pcs):
        return "firmware"
    if all(p < SMC_FIRMWARE_PC for p in pcs):
        return "rom"
    return "mixed"


def trace_pc(bar, ms, period_ms=1.0, origin_ns=None):
    """Sample the SMC program counter every period_ms for ms, on absolute deadlines:
    the target for sample i is start plus i periods, so a sample that is late does not
    push the rest of the trace. Each sample carries its offset in milliseconds and the
    wall-clock time it was taken, because a trace is evidence about ordering. Offsets
    are measured from origin_ns when a caller names one, which is how a trace taken
    after a trigger reports its milliseconds since that trigger."""
    period_ns = int(period_ms * 1_000_000)
    start = time.perf_counter_ns()
    origin = start if origin_ns is None else origin_ns
    wall0 = time.time_ns()
    samples, i = [], 0
    while True:
        now = time.perf_counter_ns()
        if now - start >= ms * 1_000_000:
            break
        wait = start + i * period_ns - now
        if wait > 0:
            time.sleep(wait / 1_000_000_000)
        pc = bar.smc_rd(SMC_PC_C)
        took = time.perf_counter_ns() - origin
        samples.append({"t_ms": round(took / 1_000_000, 3),
                        "wall_ns": wall0 + (took - (start - origin)), "pc": hx(pc)})
        i += 1
    pcs = [ival(s["pc"]) for s in samples]
    return {"window_ms": ms, "period_ms": period_ms, "samples": samples,
            "count": len(samples), "pc_moving": len(set(pcs)) > 1,
            "dead_samples": sum(1 for p in pcs if p == 0xFFFFFFFF),
            "pc_low": hx(min(pcs)), "pc_high": hx(max(pcs)), "range": pc_range(pcs)}


def write_trace_csv(trace, path):
    """The trace as the brief's report wants it: t_ms,pc, one line per sample."""
    with open(path, "w") as f:
        f.write("t_ms,pc\n")
        for s in trace["samples"]:
            f.write("%s,%s\n" % (s["t_ms"], s["pc"]))


def quiesce(bar, rep):
    """radeon's engine-halt preamble, bounded waits throughout. The four
    engine-halt groups and the MC-idle poll are the driver's; its clock and
    power gating teardown (cik_fini_cg, cik_fini_pg) and evergreen_mc_stop's
    display and arbitration steps are not ported."""
    bar.wr(Q_CP_ME_CNTL, Q_CP_ME_HALT)
    step(rep, "CP_ME_CNTL: ME, PFP and CE halted")
    bar.wr(Q_CP_MEC_CNTL, Q_MEC_HALTS)
    step(rep, "CP_MEC_CNTL: ME1 and ME2 halted")
    for name, off in (("SDMA0", Q_SDMA0_ME_CNTL), ("SDMA1", Q_SDMA1_ME_CNTL)):
        tmp = bar.rd(off)
        bar.wr(off, tmp | Q_SDMA_HALT)
        step(rep, "%s ME_CNTL halted (was %s)" % (name, hx(tmp)))
    bar.wr(Q_RLC_CNTL, 0)
    step(rep, "RLC_CNTL: RLC stopped")
    tmp = bar.rd(Q_CP_INT_CNTL_RING0)
    bar.wr(Q_CP_INT_CNTL_RING0, tmp & ~Q_GUI_IDLE_INTS)
    step(rep, "CP GUI idle interrupts disabled")
    # cik_wait_for_rlc_serdes: per SE and SH the CU master idle, then the
    # non-CU masters with everything selected. Hawaii has 4 SE and 2 SH.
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
    bar.wr(Q_GRBM_GFX_INDEX, 0)     # the driver restores the default index
    step(rep, "RLC serdes idle (waits hit %d times)" % busy_seen)
    for _ in range(1000):
        if (bar.rd(Q_SRBM_STATUS) & 0x1F00) == 0:
            step(rep, "MC idle")
            break
    else:
        step(rep, "MC idle poll timed out (radeon warns and continues)")
    time.sleep(0.00005)              # the driver's udelay(50)


def wedge_witness(bar):
    return {"cp_stat": hx(bar.rd(S_CP_STAT)), "cpf_status": hx(bar.rd(S_CP_CPF_STATUS)),
            "stalled1": hx(bar.rd(S_STALLED1)), "stalled2": hx(bar.rd(S_STALLED2)),
            "stalled3": hx(bar.rd(S_STALLED3))}


def pulse(bar, off, bits, rep, name):
    """radeon's soft-reset pulse (cik_gpu_soft_reset): set, read back, 50 us,
    clear, read back."""
    before = bar.rd(off)
    bar.wr(off, before | bits)
    bar.rd(off)
    time.sleep(0.00005)
    tmp = bar.rd(off)
    bar.wr(off, tmp & ~bits)
    after = bar.rd(off)
    step(rep, "%s pulsed over bits %s (was %s, now %s)" % (name, hx(bits), hx(before), hx(after)))
    return before, after


def load_regs(path):
    """The snap list. Every entry declares its tier: tier 1 is read by every snap and
    is the set the runbook reasons from; tier 2 is read only by a snap given --tier2,
    so the wide witness set is measured without becoming the default. An entry names
    one of three access paths: "off" (a direct MMIO byte offset), "smc" (an SMC
    indirect index) or "pcie" (the PCIE block's index pair). Only an "off" entry can
    carry a sentinel, because that is the path --mark writes."""
    with open(path) as f:
        spec = json.load(f)
    regs = []
    for r in spec["regs"]:
        name, dom = r["name"], r["domain"]
        if r.get("tier") not in (1, 2):
            raise Refused("regs file: %s declares no tier (1 or 2)" % name)
        if "smc" in r:
            if r["smc"] in (None, "TODO"):
                raise Refused("regs file: %s has no SMC index yet" % name)
            e = {"name": name, "domain": dom, "tier": r["tier"], "smc": ival(r["smc"])}
        elif "pcie" in r:
            if r["pcie"] in (None, "TODO"):
                raise Refused("regs file: %s has no PCIE index yet" % name)
            e = {"name": name, "domain": dom, "tier": r["tier"], "pcie": ival(r["pcie"])}
        else:
            if r.get("off") in (None, "TODO"):
                raise Refused("regs file: %s has no byte offset yet" % name)
            e = {"name": name, "domain": dom, "tier": r["tier"], "off": ival(r["off"])}
            if e["off"] % 4:
                raise Refused("regs file: %s offset not dword aligned" % name)
            if r.get("sentinel") not in (None, "TODO"):
                e["sentinel"] = ival(r["sentinel"])
        regs.append(e)
    return regs


def read_reg(bar, r):
    if "smc" in r:
        return bar.smc_rd(r["smc"])
    if "pcie" in r:
        return bar.pcie_rd(r["pcie"])
    return bar.rd(r["off"])


def liveness(bar):
    """The card's three liveness witnesses, read by every hardware mode.

    mmio_live is BIF path liveness: BIF_RESET_EN answers with a value that is
    neither all-ones nor zero (0xabc906d8 is what this card holds while the
    chip is powered and in D0), so MMIO reaches the chip and the BIF block is
    out of reset. This is the gate a mode uses. posted is CONFIG_MEMSIZE
    non-zero, and it says the card finished posting, not that MMIO works: an
    unposted card reads CONFIG_MEMSIZE 0, which is why CONFIG_MEMSIZE cannot
    be the gate for a mode that only needs the path. Whether the two
    witnesses really come apart on the unposted card is what the executor
    trials ask, which is why both are recorded. asic_init_complete is
    BIOS_SCRATCH_7 bit 9, the VBIOS's own flag. posted_agrees says whether
    the two agree; it is recorded and never gates."""
    bif = bar.rd(BIF_RESET_EN)
    mem = bar.rd(CONFIG_MEMSIZE)
    scratch7 = bar.rd(BIOS_SCRATCH_7)
    sup = bar.rd(MC_SEQ_SUP_CNTL)
    alive = bif not in (0xFFFFFFFF, 0)
    # A bit taken from an all-ones read is not a state: on a dead path the two
    # bit-derived fields say "not observed" rather than reporting the ones as flags.
    return {"bif_reset_en": hx(bif), "config_memsize": hx(mem),
            "bios_scratch_7": hx(scratch7),
            "mc_seq_sup_cntl": hx(sup), "mc_run": bool(sup & 1) if alive else None,
            "mmio_live": alive,
            "posted": mem not in (0xFFFFFFFF, 0),
            "asic_init_complete": bool(scratch7 & ASIC_INIT_COMPLETE) if alive else None,
            "posted_agrees": alive == (mem not in (0xFFFFFFFF, 0))}


def record_liveness_after(bar, rep):
    """The witnesses re-read after a rung, recorded under the names the ledger
    columns use. Returns BIF path liveness, which is what a mode keys on."""
    after = liveness(bar)
    rep["mmio_live_after"] = after["mmio_live"]
    rep["posted_after"] = after["posted"]
    rep["mc_run_after"] = after["mc_run"]
    return after["mmio_live"]


def record_smc_witnesses(bar, rep, key="smc"):
    """Put the SMC's three fields in a mode's report. The three fields and mc_run are
    in every run's evidence because no verdict should rest on a report that lacks
    them; a mode that cannot see the SMC says so by refusing rather than reporting a
    state it did not observe. One clock read, not two: the reading is the check."""
    state = smc_state(bar)
    if state["smc_dead_index"]:
        raise Refused(SMC_INDEX_DEAD)
    rep[key] = state


def run_hw(a, rep, body):
    """Shared hardware envelope: identity, holders, D0, COMMAND, BAR5, restore."""
    dev = Dev(a.sysfs_root, a.bdf)
    if not os.path.isdir(dev.path):
        raise Refused("no such device " + dev.path)
    vid, did = dev.cfg(0, 2), dev.cfg(2, 2)
    rep["config_id_before"] = "%04x:%04x" % (vid, did)
    if vid == 0xFFFF:
        raise CardGone("config reads ffff: STOP. Cold boot required.")
    if vid != 0x1002 or did not in HAWAII_IDS:
        raise Refused("not a Hawaii GPU")
    grp, holders = vfio_holders(a.sysfs_root, dev)
    rep["iommu_group"] = grp
    rep["driver"] = dev.driver()
    rep["reset_method"] = dev.attr("reset_method")
    if holders:
        raise Refused("VFIO device is open: " + "; ".join(holders))
    old_ctl = dev.attr("power/control")
    old_cmd = dev.cfg(PCI_COMMAND, 2)
    rep["power_state_before"] = dev.attr("power_state")
    rep["command_before"] = "0x%04x" % old_cmd
    bar = None
    try:
        if old_ctl is not None and old_ctl != "on":
            dev.set_attr("power/control", "on")
            time.sleep(0.05)
        rep["power_state_active"] = dev.attr("power_state")
        if rep["power_state_active"] not in (None, "D0"):
            raise Refused("device not in D0 after power/control=on")
        dev.cfg_write(PCI_COMMAND, 2, PCI_COMMAND_MEMORY)
        # The enable write is not always taken: on 2026-12-05 vfio held the device's enable reference and the
        # write left memory decode clear, so every read returned all-ones and the card was reported dead.
        # Read the register back and refuse by name, because all-ones here means "disabled", not "dead".
        cmd = dev.cfg(PCI_COMMAND, 2)
        if not cmd & PCI_COMMAND_MEMORY:
            raise Refused(DECODE_REMEDY.format(bdf=os.path.basename(dev.path))
                          + "\nThe enable write this tool makes was not taken; the command register still "
                            "reads 0x%04x." % cmd)
        bar = Bar(os.path.join(dev.path, "resource5"))
        rep["bar5_size"] = hex(bar.size)
        rep.update(liveness(bar))
        body(dev, bar)
    finally:
        if bar is not None:
            try:
                bar.close()
            except Exception as e:
                rep["bar_close_error"] = str(e)
        try:
            dev.cfg_write(PCI_COMMAND, 2, old_cmd)
        except OSError as e:
            rep["command_restore_error"] = str(e)
        if old_ctl is not None and old_ctl != "on":
            try:
                dev.set_attr("power/control", old_ctl)
            except OSError as e:
                rep["power_restore_error"] = str(e)
        vid2, did2 = dev.cfg(0, 2), dev.cfg(2, 2)
        rep["config_id_after"] = "%04x:%04x" % (vid2, did2)
        if vid2 == 0xFFFF:
            rep["STOP"] = "config reads ffff after the run. Do nothing else. Cold boot."


def mode_probe(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            rep["note"] = "BAR5 not live: SMC and strap reads skipped"
            return
        rep.update(smc_state(bar))
        strap = bar.rd(FUSESTRAP0)
        rep["fusestrap0"] = hx(strap)
        rep["fusestrap_px_capable"] = bool(strap & 2)   # STRAP_BIF_PX_CAPABLE, bit 1
        rep["baco_cntl"] = hx(bar.rd(BACO_CNTL))
    run_hw(a, rep, body)


def mc_stop(bar, rep):
    """The two writes of radeon's evergreen_mc_stop a headless trial needs, in its
    order: FB access off, then the shared channel blacked out, each read back (the
    advisor's note F6). Nothing here restores them: the config reset is expected to
    undo both, and the post-reset snap is what says whether it did.

    radeon's display and arbitration steps are not ported. There is no display to
    stop on this rig, and if a diff shows the heads matter they join as their own
    row, not inside this one."""
    out = {}
    fb = bar.rd(BIF_FB_EN)
    bar.wr(BIF_FB_EN, 0)
    fb_back = bar.rd(BIF_FB_EN)
    out["bif_fb_en_before"], out["bif_fb_en_readback"] = hx(fb), hx(fb_back)
    step(rep, "BIF_FB_EN was %s, written 0, reads back %s" % (hx(fb), hx(fb_back)))
    black = bar.rd(MC_SHARED_BLACKOUT_CNTL)
    bar.wr(MC_SHARED_BLACKOUT_CNTL, black | 1)
    black_back = bar.rd(MC_SHARED_BLACKOUT_CNTL)
    out["blackout_before"], out["blackout_readback"] = hx(black), hx(black_back)
    step(rep, "MC_SHARED_BLACKOUT_CNTL was %s, bit 0 set, reads back %s"
              % (hx(black), hx(black_back)))
    return out


# Brief v4's witnesses. Each entry: id, name, byte offset in BAR5, and how completion is judged.
# The predicates and the reset values come from the campaign's own snaps, recorded in the row's
# pre-registration: the acting rows' post.json gives every reset value, the after-pass snap gives the
# before value, and a witness whose before value already satisfies its predicate has no signal for that
# run, which is reported as `no-signal` rather than as instant completion.
# The revised ladder's window (brief v4 as revised): three reads and no others, because every register of a
# block held in reset is withdrawn as evidence. The counter comes through the indirect port, the marker sits in
# the BIF domain, and the posted-memory register is outside every reset domain.
RUNG_SCRATCH = 0x00005438          # BIF_SCRATCH0, where the tool's own marker lives: the register
                                   # list puts it at 0x5438, and 0x8010 is GRBM_STATUS, which a first
                                   # version read by mistake and reported as a moved marker
RUNG_MEMSIZE = 0x00005428          # CONFIG_MEMSIZE
RUNG_PATTERN = 0xA5A50000          # written after the window and read back to prove the path answers

COMPLETION_WATCH = [
    ("W0", "CONFIG_MEMSIZE", "0x5428", "context"),        # the posting witness, kept for the gate's poll block
    ("W1", "SCRATCH_REG0", "0x30100", "mark"),
    ("W2", "SCRATCH_REG1", "0x30104", "mark"),
    ("W3", "MC_SEQ_SUP_CNTL", hex(MC_SEQ_SUP_CNTL), "mc-run-clear"),
    ("W4", "SDMA0_GFX_RB_RPTR", "0xD20C", "equals:0x00000000"),
    ("W5", "SDMA1_GFX_RB_RPTR", "0xDA0C", "equals:0x00000000"),
    ("W6", "CP_ME_CNTL", hex(0x86D8), "equals:0x15000000"),
]
COMPLETION_SLOW = [("W7", "SMC_PC_C", 1), ("W8", "CONFIG_STATUS", 5)]
COMPLETION_RESET_VALUES = {"W4": 0x00000000, "W5": 0x00000000, "W6": 0x15000000}


def rung_window(bar, a, t0):
    """Sample the three permitted reads for the hold and return the block the ladder's rows are judged on.

    The counter is read once a millisecond through the indirect port; the marker and the posted-memory register
    once a round. No GFX, SDMA, CP or MC register is touched, which is the rule the withdrawn instrument broke.
    """
    hold = parse_hold(a.hold) or {"mode": "fixed", "ms": a.poll_ms}
    # A zero hold is a hold: `fixed:0` asks for the halt with no waiting, and `0 or default` would silently
    # turn it into the 250 ms poll. That is exactly the shape Z0 exists to test.
    ms = hold.get("ms")
    if ms is None:
        ms = hold.get("timeout_ms")
    if ms is None:
        ms = a.poll_ms
    end = t0 + ms * 1_000_000
    pcs, pc_changes = [], []
    scratch_first = scratch_last = None
    mem_first = mem_last = None
    scratch_changed = False
    rounds = 0
    next_pc = t0
    while True:
        now = time.perf_counter_ns()
        if now >= next_pc:
            next_pc = now + 1_000_000
            pc = bar.smc_rd(SMC_PC_C)
            pcs.append((round((now - t0) / 1e6, 3), hx(pc)))
            if len(pcs) > 1 and pcs[-1][1] != pcs[-2][1] and len(pc_changes) < 400:
                pc_changes.append(pcs[-1])
        sc = bar.rd(RUNG_SCRATCH)
        mem = bar.rd(RUNG_MEMSIZE)
        if scratch_first is None:
            scratch_first = sc
        scratch_last = sc
        if sc != scratch_first:
            scratch_changed = True
        if mem_first is None:
            mem_first = mem
        mem_last = mem
        rounds += 1
        if now >= end:
            break
    span = (time.perf_counter_ns() - t0) / 1e6
    pcs_int = [int(v, 16) for _, v in pcs]
    return {"hold_ms": ms, "span_ms": round(span, 3), "rounds": rounds, "_pairs": pcs,
            "counter": {"samples": len(pcs), "first": pcs[0] if pcs else None,
                        "last": pcs[-1] if pcs else None,
                        "min": hx(min(pcs_int)) if pcs_int else None,
                        "max": hx(max(pcs_int)) if pcs_int else None,
                        "changes": len(pc_changes), "first_changes": pc_changes[:12]},
            "scratch": {"first": hx(scratch_first) if scratch_first is not None else None,
                        "last": hx(scratch_last) if scratch_last is not None else None,
                        "changed": scratch_changed},
            "memsize": {"first": hx(mem_first) if mem_first is not None else None,
                        "last": hx(mem_last) if mem_last is not None else None}}


def pattern_test(bar, rep):
    """Write a pattern to the scratch register, read it back, and restore what was there.

    A row whose pattern does not come back is void: the read path was not answering when the row finished, and
    a completion claim from such a row would be the false witness this campaign has already met twice.
    """
    before = bar.rd(SCRATCH_REG0 if "SCRATCH_REG0" in globals() else 0x00030100)
    pattern = RUNG_PATTERN | (before & 0xFFFF)
    bar.wr(0x00030100, pattern)
    back = bar.rd(0x00030100)
    bar.wr(0x00030100, before)
    restored = bar.rd(0x00030100)
    rep["pattern_test"] = {"wrote": hx(pattern), "read_back": hx(back), "ok": back == pattern,
                           "restored": hx(restored), "restored_ok": restored == before}


def _clear_time(w):
    """When a witness finished: the measured change, or the first-sample bound for an early change."""
    if not w:
        return None
    early = w.get("early_ms")
    if early is not None:
        return early
    return w.get("first_change_ms")


def _sentinel_value(regs_path, name):
    """The mark value the list declares for a sentinel register, or None when it declares none."""
    if not regs_path:
        return None
    for r in load_regs(regs_path):
        if r["name"] == name:
            return _as_int(r["sentinel"]) if r.get("sentinel") else None
    return None


def parse_hold(spec):
    """`fixed:<ms>` or `gated:<settle_ms>:<timeout_ms>`, the two window modes brief v4 asks for."""
    if not spec:
        return None
    parts = spec.split(":")
    try:
        if parts[0] == "fixed" and len(parts) == 2:
            return {"mode": "fixed", "ms": int(parts[1])}
        if parts[0] == "gated" and len(parts) == 3:
            return {"mode": "gated", "settle_ms": int(parts[1]), "timeout_ms": int(parts[2])}
    except ValueError:
        pass
    raise Refused("--hold %r is neither fixed:<ms> nor gated:<settle_ms>:<timeout_ms>" % spec)


def completed_predicate(kind, mark):
    """The test that says a witness has finished, in the form the loop can call on a raw read."""
    if kind == "mark":
        return lambda v, m=mark: v != m
    if kind == "mc-run-clear":
        return lambda v: not (v & 1)
    if kind.startswith("equals:"):
        want = int(kind.split(":", 1)[1], 16)
        return lambda v, w=want: v == w
    return None


def completion_witnesses(a, marks):
    """The witness list, built before the write so the loop's first read is the first thing after it.

    Phase A's lesson: the clearing completes inside the few microseconds between the config write and the
    first read, so anything done between those two is time the measurement cannot recover.
    """
    wits = []
    for wid, name, off, kind in COMPLETION_WATCH:
        o = int(off, 16) if isinstance(off, str) else off
        mark = marks.get(name)
        wits.append({"id": wid, "name": name, "off": o, "kind": kind,
                     "mark": hx(mark) if mark is not None else None,
                     "predicate": completed_predicate(kind, mark), "has_signal": None,
                     "pre": None, "pre_ns": None, "first_sample_ns": None,
                     "before": None, "first_change_ns": None, "first_change": None,
                     "early": None, "changed_to": None, "final": None, "reads": 0, "ff": 0})
    return wits


def completion_prepass(bar, wits, t0):
    """One read per witness, as close to the config write as the tool can get.

    These values are the baseline the completion test runs against. Deriving the baseline from inside the
    window instead, as the first version did, reported every witness as having no signal, because by the
    first in-window read the reset had already done its work.
    """
    for w in wits:
        w["pre"] = bar.rd(w["off"])
        w["pre_ns"] = time.perf_counter_ns() - t0


def completion_window(bar, dev, a, t0_ref, marks, wits, prepassed):
    """Round-robin the MMIO witnesses until the hold policy says stop. Returns the report block.

    Nothing is written here. The only writes in the sequence are the config trigger, the scope bit the
    guard owns, and the sentinels `--mark` put down beforehand, and the witness values depend on the mark
    being the thing that gives W1 and W2 their signal.
    """
    hold = parse_hold(a.hold) or {"mode": "fixed", "ms": a.poll_ms}
    ns = lambda ms: ms * 1_000_000
    if not prepassed:
        completion_prepass(bar, wits, t0_ref)
    slow = [{"id": wid, "name": name, "every_ms": every, "before": None, "last": None, "first": None,
             "reads": 0} for wid, name, every in COMPLETION_SLOW]
    events = []
    t0 = time.perf_counter_ns()
    gaps = []
    last_t = None
    pc_next = smc_next = cfg_next = t0
    ff_total = 0
    mem_reads = 0
    mem_first = None
    deadline = t0 + ns(hold.get("ms") or hold.get("timeout_ms") or a.poll_ms)
    all_done_at = None
    rounds = 0
    while True:
        now = time.perf_counter_ns()
        if last_t is not None:
            gaps.append(now - last_t)
        last_t = now
        for w in wits:
            v = bar.rd(w["off"])
            w["reads"] += 1
            if v == 0xFFFFFFFF:
                w["ff"] += 1
                ff_total += 1
            if w["first_sample_ns"] is None:
                w["first_sample_ns"] = now - t0
                w["before"] = w["pre"]
                if w["predicate"] is not None:
                    w["has_signal"] = not w["predicate"](w["pre"])
                    if w["has_signal"] and w["predicate"](v):
                        # Already at its reset value on the first read after the write. The completion
                        # time is somewhere between the pre-pass and this sample, so the sample's
                        # timestamp is the honest bound and the value is recorded as an early change.
                        w["early"] = round((now - t0) / 1e6, 3)
                        w["changed_to"] = hx(v)
                        events.append((now - t0, w["id"], hx(v)))
                else:
                    w["has_signal"] = False
            elif (w["predicate"] is not None and w["has_signal"] and w["first_change_ns"] is None
                  and w["early"] is None and w["predicate"](v)):
                w["first_change_ns"] = now - t0
                w["first_change"] = round((now - t0) / 1e6, 3)
                w["changed_to"] = hx(v)
                events.append((now - t0, w["id"], hx(v)))
            w["final"] = v
            if w["name"] == "CONFIG_MEMSIZE":
                mem_reads += 1
                if mem_first is None:
                    mem_first = v
        if now >= pc_next:
            # W7 is the context witness: the counter moving through the firmware range is the picture of
            # firmware working, and it is read through the same indirect port the guard uses, so it is
            # sampled once a millisecond rather than every round.
            pc_next = now + ns(1)
            for w in slow:
                if w["name"] == "SMC_PC_C":
                    w["reads"] += 1
                    pc = hx(bar.smc_rd(SMC_PC_C))
                    if w["before"] is None:
                        w["before"] = pc
                    w["last"] = pc
                    if w["first"] is None and pc != w["before"]:
                        w["first"] = pc
                        events.append((now - t0, w["id"], pc))
        if now >= cfg_next:
            # W8 is the config byte the diff reports on every acting row. sysfs pread is slow, so 5 ms.
            cfg_next = now + ns(5)
            for w in slow:
                if w["name"] == "CONFIG_STATUS":
                    w["reads"] += 1
                    v = hx(dev.cfg(0x06, 1))      # cfg returns the byte as an int
                    if w["before"] is None:
                        w["before"] = v
                    w["last"] = v
                    if w["first"] is None and v != w["before"]:
                        w["first"] = v
                        events.append((now - t0, w["id"], v))
        signal = [w for w in wits if w["has_signal"] and w["predicate"] is not None]
        if signal and all(w["first_change_ns"] is not None or w["early"] is not None for w in signal):
            if all_done_at is None:
                all_done_at = now
            elif hold["mode"] == "gated" and now - all_done_at >= ns(hold["settle_ms"]):
                break
        if hold["mode"] == "fixed" and now - t0 >= ns(hold["ms"]):
            break
        if now >= deadline:
            break
        rounds += 1
    span = time.perf_counter_ns() - t0
    for w in wits:
        w.pop("predicate", None)
    gaps.sort()
    out = {
        "hold": hold, "span_ms": round(span / 1e6, 3), "rounds": rounds,
        "loop_period_us_median": round(gaps[len(gaps) // 2] / 1e3, 1) if gaps else None,
        "loop_period_us_max": round(gaps[-1] / 1e3, 1) if gaps else None,
        "ffffffff_reads": ff_total,
        "completed": bool([w for w in wits if w["has_signal"]]) and all(
            w["first_change_ns"] is not None or w["early"] is not None
            for w in wits if w["has_signal"]),
        "timed_out": hold["mode"] == "gated" and all_done_at is None,
        "witnesses_completed": sum(1 for w in wits
                                   if w["first_change_ns"] is not None or w["early"] is not None),
        "witnesses_early": sum(1 for w in wits if w["early"] is not None),
        "first_sample_us": round(min((w["first_sample_ns"] for w in wits
                                      if w["first_sample_ns"] is not None), default=None) / 1000.0, 1)
                             if any(w["first_sample_ns"] is not None for w in wits) else None,
        "witnesses_with_signal": sum(1 for w in wits if w["has_signal"]),
        "completion_ms": max((max([x for x in (w["first_change"], w["early"]) if x is not None])
                              for w in wits if w["has_signal"]
                              and (w["first_change"] is not None or w["early"] is not None)),
                             default=None),
        "completion_measured_ms": max((w["first_change"] for w in wits
                                       if w["first_change"] is not None), default=None),
        "completion_bound": bool(wits) and all(w["early"] is not None for w in wits if w["has_signal"])
                            and bool([w for w in wits if w["has_signal"]]),
        "witnesses": [{"id": w["id"], "name": w["name"], "kind": w["kind"], "mark": w["mark"],
                       "signal": w["has_signal"], "before": hx(w["before"]) if w["before"] is not None else None,
                       "first_sample_us": round(w["first_sample_ns"] / 1000.0, 1)
                                          if w["first_sample_ns"] is not None else None,
                       "early_ms": w["early"],
                       "first_change_ms": w["first_change"], "changed_to": w["changed_to"],
                       "final": hx(w["final"]) if w["final"] is not None else None,
                       "reads": w["reads"], "ffffffff_reads": w["ff"]} for w in wits],
        "slow_witnesses": slow,
    }
    return out, events


def _as_int(v):
    """A register's offset or mark, whether the list carried it as text or the loader parsed it."""
    return int(v, 16) if isinstance(v, str) else int(v)


def resolve_sentinel(regs_path, name):
    """The offset and the mark value of one named sentinel register, from the campaign's list.

    Only an `off`-access register with a declared sentinel can answer a completion poll: the poll reads
    the mark back through the same path `--mark` wrote it, and an SMC-index register would put the poll
    itself on the indirect path the reset is acting on.
    """
    for r in load_regs(regs_path):
        if r["name"] == name:
            if r.get("access", "off") != "off":
                raise Refused("--complete %s: the completion poll reads MMIO directly, and %s is "
                              "reached through the %s path. Name a direct-offset sentinel."
                              % (name, name, r.get("access")))
            if not r.get("sentinel"):
                raise Refused("--complete %s: the list carries no sentinel value for it, so nothing "
                              "can tell cleared from marked. Sentinels exist only on scratch-class "
                              "registers." % name)
            return _as_int(r["off"]), _as_int(r["sentinel"])
    raise Refused("--complete %s: no such register in %s" % (name, regs_path))


def completion_init(a, name):
    if not a.regs:
        raise Refused("--complete needs --regs: the poll compares the live read against the mark value "
                      "declared in the same list --mark wrote, so the list is part of the witness. Name "
                      "the file you marked with, as the runbook does for snap and unmark.")
    comp = resolve_sentinel(a.regs, name)
    return {"sentinel": name, "offset": hx(comp[0]), "mark": hx(comp[1]), "_off": comp[0],
            "_mark": comp[1], "period_ms": 1, "deadline_ms": a.complete_ms, "samples": 0,
            "sentinel_cleared_ms": None, "mc_run_clear_ms": None, "both_cleared_ms": None,
            "sampled_ms": 0.0, "mc_run_at_first_sample": None}


def completion_sample(bar, comp, t0, t):
    """One 1 ms sample of the two completion witnesses. Observation only: nothing here writes."""
    el = round((t - t0) / 1e6, 3)
    comp["samples"] += 1
    comp["sampled_ms"] = round((t - t0) / 1e6, 3)
    if comp["sentinel_cleared_ms"] is None and bar.rd(comp["_off"]) != comp["_mark"]:
        comp["sentinel_cleared_ms"] = el
    sup = bar.rd(MC_SEQ_SUP_CNTL)
    if comp["mc_run_at_first_sample"] is None:
        comp["mc_run_at_first_sample"] = bool(sup & 1)
    if comp["mc_run_clear_ms"] is None and not (sup & 1):
        comp["mc_run_clear_ms"] = el
    if (comp["sentinel_cleared_ms"] is not None and comp["mc_run_clear_ms"] is not None
            and comp["both_cleared_ms"] is None):
        comp["both_cleared_ms"] = el


def mode_reset(a, rep):
    def body(dev, bar):
        live = rep["mmio_live"]
        rep["scope"] = a.scope
        if a.pc_trace and not live:
            raise Refused("--pc-trace refused: BAR5 is not live, so the program counter cannot be "
                          "read. The config write itself needs no MMIO; ask for the trace on a card "
                          "whose path answers.")
        if a.allow_clock_off and (a.scope != "gfx" or a.rst_mode != "keep"):
            raise Refused("--allow-clock-off is X1n's row only: it needs --scope gfx and "
                          "--rst-mode keep, where a halted clock can still be a GFX-scope "
                          "control. Nothing was written.")
        if a.rst_mode != "keep" and a.scope != "gfx":
            raise Refused("--rst-mode %s writes the SMC's scope bit, and only the gfx sequence "
                          "touches the SMC at all: --scope full would carry the flag and do nothing "
                          "with it. Drop one of the two." % a.rst_mode)
        if a.scope == "gfx":
            if not live:
                raise Refused("BAR5 not live: the gfx scope reads the SMC first, as QEMU does")
            if smc_guard(bar, rep, a.force, a.allow_clock_off) is None:
                return
        if a.quiesce:
            if not live:
                raise Refused("BAR5 not live: --quiesce is MMIO")
            quiesce(bar, rep)
        if a.mc_stop:
            if not a.quiesce:
                raise Refused("--mc-stop refused without --quiesce: radeon blacks the shared channel "
                              "out only once the engines are halted, and that order is the thing "
                              "under test. Add --quiesce.")
            rep["mc_stop"] = mc_stop(bar, rep)
        scope_restore = None      # set when the scope bit was written, applied after the poll
        scope_written = None      # the original, for a refusal after the scope step
        if a.scope == "gfx":
            fuse = bar.smc_rd(FUSE_IDX)
            misc = bar.smc_rd(MISC_IDX)
            a_b, b_b = bool(misc & 2), bool(fuse & 64)
            rep["fuse"], rep["misc_before"], rep["gfx_only_a_b"] = hx(fuse), hx(misc), [a_b, b_b]
            if a.rst_mode == "keep":
                if a_b == b_b:
                    bar.wr(SMC_IND_DATA, misc ^ 2)
                    bar.rd(SMC_IND_DATA)
                    rep["gfx_only_toggled"] = True
                    scope_written = misc
                    step(rep, "gfx-only scope toggled (misc ^= 2)")
                else:
                    step(rep, "gfx-only scope left as is (a != b)")
            else:
                want = misc | 2 if a.rst_mode == "set" else misc & ~2
                bar.wr(SMC_IND_DATA, want)
                back = bar.rd(SMC_IND_DATA)
                rep["misc_at_write"] = hx(back)
                rep["gfx_only_toggled"] = False
                scope_written = misc
                step(rep, "--rst-mode %s: bit 1 written to %s without comparing the fuse (misc %s "
                          "reads %s); the config write that follows runs at %s scope"
                     % (a.rst_mode, "1" if want & 2 else "0", hx(misc), hx(back),
                        "GFX-only" if back & 2 else "whole-chip"))
                if back != misc:
                    scope_restore = misc      # returned after the poll, so the write saw it changed
        halt = not a.no_smc_halt and (a.scope == "gfx" or a.smc_halt)
        rep["smc_halt_planned"] = halt
        if a.pc_trace:
            rep["timing_note"] = ("a traced reset holds at least %d ms before its halt, where the "
                                  "proven untraced sequence halts within %d ms of the write"
                                  % (POST_CFG_TRACE_MS, a.poll_ms))
            rep["trace_pre"] = trace_pc(bar, PRE_TRACE_MS)
        try:
            guard_scope(bar, rep, allow_full=(a.rst_mode == "clear"))
        except Refused:
            if scope_written is not None:
                bar.wr(SMC_IND_DATA, scope_written)
                rep["misc_restored_on_refusal"] = hx(bar.rd(SMC_IND_DATA))
            raise
        watch_wits = None
        if a.completion_watch:
            # Built and read before the trigger lands, because the clearing is faster than the loop's
            # first read and a baseline taken after the write is a baseline of the reset's result.
            marks = {}
            for _, name, _, kind in COMPLETION_WATCH:
                if kind == "mark":
                    marks[name] = _sentinel_value(a.regs, name)
            watch_wits = completion_witnesses(a, marks)
        t0 = time.perf_counter_ns()
        if watch_wits is not None:
            completion_prepass(bar, watch_wits, t0)
        rep["cfg_write_ret"] = dev.cfg_write(CFG_RESET_OFF, 4, RESET_MAGIC)
        step(rep, "wrote 0x39d5e86b at config 0x7c (ret=%d)" % rep["cfg_write_ret"])
        if a.rung_watch:
            rep["rung_watch"] = rung_window(bar, a, t0)
            if a.out:
                # The whole counter trace, because the landmark is a move inside it and twelve changes is not
                # enough to find one. Two columns, the same shape the campaign's other traces use.
                with open(a.out + ".counter.csv", "w") as fh:
                    fh.write("t_ms,pc\n")
                    for t_ms, pc in rep["rung_watch"].pop("_pairs", []):
                        fh.write("%s,%s\n" % (t_ms, pc))
            rw = rep["rung_watch"]
            step(rep, "rung window: %d counter sample(s) over %s ms, %d change(s), marker %s, "
                      "memsize %s" % (rw["counter"]["samples"], rw["span_ms"], rw["counter"]["changes"],
                                      "held" if not rw["scratch"]["changed"] else "MOVED",
                                      rw["memsize"]["last"]))
            rep["poll"] = {"reads": rw["rounds"], "first_value": rw["memsize"]["first"],
                           "ffffffff_reads": 0, "first_ff_ns": None, "recovered_ns": None,
                           "timed_out_in_ff": None, "note": "the rung window's posted-memory register"}
        if a.completion_watch:
            # Brief v4's window: the witnesses are the completion test, so the posting poll that follows
            # in the older path is replaced, not added to. Every field the acceptance gate reads from
            # `poll` is still filled, from W0's samples, so the gate keeps its contract either way.
            cw, events = completion_window(bar, dev, a, t0, None, watch_wits, True)
            rep["completion_watch"] = cw
            step(rep, "completion watch: %d of %d signal witness(es) completed, %d of them before the "
                      "first sample at %s us, last bound %s ms, %d rounds, %s us median period, "
                      "%d ffff read(s)"
                 % (cw["witnesses_completed"], cw["witnesses_with_signal"], cw["witnesses_early"],
                    cw["first_sample_us"], cw["completion_ms"], cw["rounds"],
                    cw["loop_period_us_median"], cw["ffffffff_reads"]))
            if a.out:
                with open(a.out + ".events.csv", "w") as fh:
                    fh.write("t_ns,witness,value\n")
                    for t_ns, wid, val in events:
                        fh.write("%d,%s,%s\n" % (t_ns, wid, val))
                rep["events_csv"] = a.out + ".events.csv"
            w0 = next((w for w in cw["witnesses"] if w["name"] == "CONFIG_MEMSIZE"), None)
            w1 = next((w for w in cw["witnesses"] if w["id"] == "W1"), None)
            w3 = next((w for w in cw["witnesses"] if w["id"] == "W3"), None)
            rep["poll"] = {"reads": w0["reads"] if w0 else 0,
                           "first_value": w0["before"] if w0 else None,
                           "ffffffff_reads": w0["ffffffff_reads"] if w0 else 0,
                           "first_ff_ns": None, "recovered_ns": None, "timed_out_in_ff": None,
                           "note": "the window is the witness round-robin, not the ffff logic"}
            rep["completion"] = {"sentinel": w1["name"] if w1 else None,
                                 "offset": "0x00030100", "mark": w1["mark"] if w1 else None,
                                 "period_ms": 0, "samples": cw["rounds"],
                                 "sampled_ms": cw["span_ms"],
                                 "deadline_ms": cw["hold"].get("ms") or cw["hold"].get("timeout_ms"),
                                 "sentinel_cleared_ms": _clear_time(w1),
                                 "mc_run_clear_ms": _clear_time(w3),
                                 "both_cleared_ms": cw["completion_ms"],
                                 "mc_run_at_first_sample": None,
                                 "timed_out": not cw["completed"]}
            first, ffc, ff_ns, ok_ns, n = (w0["before"] if w0 else None), cw["ffffffff_reads"], \
                None, None, (w0["reads"] if w0 else 0)
        elif not a.rung_watch:
            # The old posting poll. Skipped when the rung window ran, because the window is the wait and the
            # halt has to follow it directly: otherwise the measured write-to-halt interval carries the poll.
            first, ffc, ff_ns, ok_ns, n = None, 0, None, None, 0
            deadline = t0 + a.poll_ms * 1_000_000
            comp = completion_init(a, a.complete) if a.complete else None
            comp_next = t0
            while True:
                v = bar.rd(CONFIG_MEMSIZE)
                t = time.perf_counter_ns()
                n += 1
                if comp is not None and t >= comp_next:
                    completion_sample(bar, comp, t0, t)
                    comp_next = t + comp["period_ms"] * 1_000_000
                if first is None:
                    first = v
                if v == 0xFFFFFFFF:
                    ffc += 1
                    if ff_ns is None:
                        ff_ns = t - t0
                elif ff_ns is not None:
                    ok_ns = t - t0
                    break
                if t > deadline:
                    break
            if comp is not None:
                bound = t0 + a.complete_ms * 1_000_000
                comp["timed_out"] = comp["both_cleared_ms"] is None and time.perf_counter_ns() > bound
                comp.pop("_off", None), comp.pop("_mark", None)
                rep["completion"] = comp
                step(rep, "completion: sentinel %s and MC RUN %s, both cleared %s ms (deadline %d ms)"
                     % (comp["sentinel_cleared_ms"], comp["mc_run_clear_ms"], comp["both_cleared_ms"],
                        a.complete_ms))
            rep["poll"] = {"reads": n, "first_value": hx(first), "ffffffff_reads": ffc,
                           "first_ff_ns": ff_ns, "recovered_ns": ok_ns,
                           "timed_out_in_ff": ff_ns is not None and ok_ns is None}
        if a.pc_trace:
            rep["trace_after_cfg"] = trace_pc(bar, POST_CFG_TRACE_MS, origin_ns=t0)
        if scope_restore is not None:
            bar.wr(SMC_IND_DATA, scope_restore)
            back = bar.rd(SMC_IND_DATA)
            rep["misc_restored"] = hx(back)
            rep["misc_restore_ok"] = back == scope_restore
            step(rep, "the scope bit is returned as found: misc was %s before the write and reads "
                      "%s now" % (hx(scope_restore), hx(back)))
        else:
            rep["misc_restored"] = None
            rep["misc_restore_ok"] = None
        live_after = record_liveness_after(bar, rep)
        if live_after:
            rep["after_cfg_reset"] = smc_state(bar)
        if halt:
            if rep.get("clock_off_overridden"):
                rep["smc_halt"] = "already_off"
                rep["smc_halt_skipped"] = ("the SMC was halted before the write; --allow-clock-off "
                                           "left nothing to halt")
            elif live_after:
                t_halt = time.perf_counter_ns()
                # The reviewer's measure: the interval from the write to the halt, in the tool's own clock. At a
                # zero hold it is the number the quirk's mechanism turns on; at any other hold it includes it.
                rep["write_ns"] = t0
                rep["halt_ns"] = t_halt
                rep["write_to_halt_us"] = round((t_halt - t0) / 1e3, 1)
                smc_halt(bar)
                step(rep, "SMC reset and clock disable")
                rep["after_smc_halt"] = smc_state(bar)
                if a.pc_trace:
                    rep["trace_after_halt"] = trace_pc(bar, POST_HALT_TRACE_MS, origin_ns=t_halt)
            else:
                rep["smc_halt_skipped"] = "MMIO not live after the poll"
        if a.pattern_test:
            pattern_test(bar, rep)
            step(rep, "pattern test: %s (%s read back, restored %s)"
                 % ("returned" if rep["pattern_test"]["ok"] else "DID NOT return",
                    rep["pattern_test"]["read_back"], rep["pattern_test"]["restored"]))
        if a.rung_watch:
            first, ffc, ff_ns, ok_ns, n = None, 0, None, None, 0
        rep["verdict"] = {"magic_accepted_by_raw_path": rep["cfg_write_ret"] == 4,
                          "ffffffff_window_seen": ffc > 0,
                          "mmio_live_after": live_after,
                          "note": "depth is judged by snap/diff, not by this window"}
    run_hw(a, rep, body)


def mirror_enable(bar, rep):
    """MM_WR_TO_CFG_EN on; returns the original MM_CFGREGS_CNTL value to restore."""
    cntl = bar.rd(MM_CFGREGS_CNTL) & 0xFFFFFFFF
    rep["mm_cfgregs_cntl_before"] = hx(cntl)
    bar.wr(MM_CFGREGS_CNTL, (cntl | MM_WR_TO_CFG_EN) & 0xFFFFFFFF)
    return cntl


def mirror_clear(bar, rep, cntl):
    bar.wr(MM_CFGREGS_CNTL, cntl)
    rep["enable_cleared"] = bool((bar.rd(MM_CFGREGS_CNTL) & 0xFFFFFFFF) == cntl)


def poll_memsize(bar, ms, t0):
    """The reset's poll, for the mirror modes; mode_reset keeps its own inline copy."""
    first, ffc, ff_ns, ok_ns, n = None, 0, None, None, 0
    deadline = t0 + ms * 1_000_000
    while True:
        v = bar.rd(CONFIG_MEMSIZE)
        t = time.perf_counter_ns()
        n += 1
        if first is None:
            first = v
        if v == 0xFFFFFFFF:
            ffc += 1
            if ff_ns is None:
                ff_ns = t - t0
        elif ff_ns is not None:
            ok_ns = t - t0
            break
        if t > deadline:
            break
    return {"reads": n, "first_value": hx(first), "ffffffff_reads": ffc,
            "first_ff_ns": ff_ns, "recovered_ns": ok_ns,
            "timed_out_in_ff": ff_ns is not None and ok_ns is None}


def mode_mirror_probe(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: the mirror test is MMIO")
        record_smc_witnesses(bar, rep)
        m = rep["mirror"] = {}
        cfg00, mir00 = dev.cfg(0x00, 4), bar.rd(MM_MIRROR_BASE)
        m["mirror_exists_read"] = bool(mir00 == cfg00)
        m["witness"] = {
            "0x00": {"config": hx(cfg00), "mmio": hx(mir00)},
            "0x58": {"config": hx(dev.cfg(0x58, 4)),
                     "mmio": hx(bar.rd(MM_MIRROR_BASE + 0x58))},
            "0x7c": {"config": hx(dev.cfg(0x7C, 4)),
                     "mmio": hx(bar.rd(MM_MIRROR_BASE + 0x7C))},
        }
        cntl = mirror_enable(bar, m)
        step(rep, "MM_WR_TO_CFG_EN set")
        before = dev.cfg(0x3C, 4)
        m["il_test"] = {"config_before": hx(before)}
        bar.wr(MM_MIRROR_BASE + 0x3C, ((before & ~0xFF) | 0x5A) & 0xFFFFFFFF)
        step(rep, "wrote the IL byte 0x5A through MMIO 0x403C")
        after = dev.cfg(0x3C, 4)
        m["il_test"].update({
            "config_after": hx(after),
            "delivered": bool((after & 0xFF) == 0x5A),
            "other_bytes_kept": bool((after >> 8) == (before >> 8))})
        bar.wr(MM_MIRROR_BASE + 0x3C, before & 0xFFFFFFFF)
        m["il_restored"] = bool(dev.cfg(0x3C, 4) == before)
        step(rep, "IL dword restored through the mirror")
        mirror_clear(bar, m, cntl)
        step(rep, "MM_WR_TO_CFG_EN cleared")
        m["verdict"] = ("MMIO writes reach config space"
                        if m["il_test"]["delivered"] else
                        "MMIO writes do not reach config space"
                        if m["mirror_exists_read"] else
                        "no mirror on reads or writes")
    run_hw(a, rep, body)


def mode_mirror_reset(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: the mirror reset writes through MMIO")
        if a.allow_clock_off or a.rst_mode != "keep":
            raise Refused("mirror-reset has no scope or clock control: --allow-clock-off and "
                          "--rst-mode belong to reset's registered rows. Nothing was written.")
        rep["scope"] = "mirror"
        if smc_guard(bar, rep, a.force) is None:
            return
        guard_scope(bar, rep, allow_full=False)
        rep["cfg7c_before"] = hx(dev.cfg(0x7C, 4))
        cntl = mirror_enable(bar, rep)
        step(rep, "MM_WR_TO_CFG_EN set")
        t0 = time.perf_counter_ns()
        bar.wr(MM_MIRROR_BASE + CFG_RESET_OFF, RESET_MAGIC)
        step(rep, "wrote 0x39d5e86b through MMIO 0x407C")
        rep["poll"] = poll_memsize(bar, a.poll_ms, t0)
        rep["cfg7c_after"] = hx(dev.cfg(0x7C, 4))
        live_after = record_liveness_after(bar, rep)
        if live_after:
            rep["after_mirror_reset"] = smc_state(bar)
        mirror_clear(bar, rep, cntl)
        step(rep, "MM_WR_TO_CFG_EN cleared")
        rep["verdict"] = {"magic_at_config_0x7c": rep["cfg7c_after"] == hx(RESET_MAGIC),
                          "ffffffff_window_seen": rep["poll"]["ffffffff_reads"] > 0,
                          "mmio_live_after": live_after,
                          "note": "depth is judged by snap/diff, not by this window"}
    run_hw(a, rep, body)


def mode_mirror_write(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: the mirror write test is MMIO")
        record_smc_witnesses(bar, rep)
        m = rep["mirror_write"] = {}
        before_cfg = dev.cfg(0x3C, 4)
        before_mmio = bar.rd(MM_MIRROR_BASE + 0x3C)
        cntl_before = bar.rd(MM_CFGREGS_CNTL) & 0xFFFFFFFF
        m["before"] = {"config_3c": hx(before_cfg), "mmio_403c": hx(before_mmio),
                       "mm_cfgregs_cntl": hx(cntl_before)}
        bar.wr(MM_CFGREGS_CNTL, 0x8)
        m["cntl_readback_after_0x8"] = hx(bar.rd(MM_CFGREGS_CNTL) & 0xFFFFFFFF)
        step(rep, "MM_CFGREGS_CNTL written 0x8 and read back at once")
        results = []
        for name, width, marker in (("dword", 4, 0x5A), ("halfword", 2, 0xA6),
                                    ("byte", 1, 0x77)):
            cfg_now = dev.cfg(0x3C, 4)
            low_mask = (1 << (width * 8)) - 1
            if width == 4:
                value = ((cfg_now & ~0xFF) | marker) & 0xFFFFFFFF
                bar.wr(MM_MIRROR_BASE + 0x3C, value)
                mmio_after = bar.rd(MM_MIRROR_BASE + 0x3C)
            elif width == 2:
                value = ((cfg_now & 0xFFFF & ~0xFF) | marker) & 0xFFFF
                bar.wr16(MM_MIRROR_BASE + 0x3C, value)
                mmio_after = bar.rd16(MM_MIRROR_BASE + 0x3C)
            else:
                value = marker
                bar.wr8(MM_MIRROR_BASE + 0x3C, value)
                mmio_after = bar.rd8(MM_MIRROR_BASE + 0x3C)
            cfg_after = dev.cfg(0x3C, 4)
            low = value & low_mask
            entry = {
                "width": name,
                "written": "0x%0*x" % (width * 2, value),
                "config_after": hx(cfg_after),
                "mmio_after": hx(mmio_after),
                "delivered": bool((cfg_after & low_mask) == low),
                "mmio_reflects": bool((mmio_after & low_mask) == low),
                "other_lanes_kept": bool(
                    (cfg_after & ~low_mask) == (cfg_now & ~low_mask)),
            }
            results.append(entry)
            step(rep, "%s write at 0x403C: config %s, mmio %s" %
                 (name, entry["config_after"], entry["mmio_after"]))
        m["writes"] = results
        bar.wr(MM_MIRROR_BASE + 0x3C, before_cfg & 0xFFFFFFFF)
        step(rep, "the IL dword restored through the mirror")
        bar.wr(MM_CFGREGS_CNTL, cntl_before)
        m["enable_cleared"] = bool(
            (bar.rd(MM_CFGREGS_CNTL) & 0xFFFFFFFF) == cntl_before)
        m["il_restored_config"] = bool(dev.cfg(0x3C, 4) == before_cfg)
        m["il_restored_mmio"] = bool(
            bar.rd(MM_MIRROR_BASE + 0x3C) == (before_cfg & 0xFFFFFFFF))
        step(rep, "MM_CFGREGS_CNTL restored; both readbacks verify")
        m["verdict"] = {
            "cntl_readback_after_0x8": m["cntl_readback_after_0x8"],
            "delivered": {r["width"]: r["delivered"] for r in results},
            "mmio_reflects": {r["width"]: r["mmio_reflects"] for r in results},
            "il_restored_config": m["il_restored_config"],
            "il_restored_mmio": m["il_restored_mmio"],
            "enable_cleared": m["enable_cleared"]}
    run_hw(a, rep, body)


def mode_smc_halt(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: the SMC halt is MMIO only")
        smc_index_or_die(bar)
        rep["smc_before"] = smc_state(bar)
        rep["reset_cntl_before"] = hx(bar.smc_rd(SMC_SYSCON_RESET_CNTL))
        rep["clock_cntl_before"] = hx(bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0))
        smc_halt(bar)
        step(rep, "SMC reset and clock disable (vfio_radeon_reset's tail, MMIO only)")
        time.sleep(0.05)
        rep["smc_after"] = smc_state(bar)
        rep["verdict"] = {
            "smc_running_before": rep["smc_before"]["smc_running"],
            "smc_running_after": rep["smc_after"]["smc_running"],
            "clock_cntl_0_after": rep["smc_after"]["smc_clock_cntl_0"],
            "pc_after": rep["smc_after"]["smc_pc_c"]}
    run_hw(a, rep, body)


def mode_pc_trace(a, rep):
    """Read-only: what the SMC's program counter does over a window. An all-ones
    sample is recorded as data, not refused: the trace's value is what the counter
    did, including a dead window, and no write depends on it."""
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: a program-counter trace is SMC indirect reads")
        rep["smc"] = smc_state(bar)
        trace = trace_pc(bar, a.ms)
        rep["trace"] = trace
        rep["verdict"] = {"pc_moving": trace["pc_moving"], "range": trace["range"],
                          "pc_low": trace["pc_low"], "pc_high": trace["pc_high"],
                          "samples": trace["count"]}
        if a.out:
            csv_path = a.out + ".csv"
            write_trace_csv(trace, csv_path)
            rep["trace_csv"] = csv_path
            step(rep, "trace written to %s (%d samples)" % (csv_path, trace["count"]))
    run_hw(a, rep, body)


def mode_smc_start(a, rep):
    """Turn the SMC's clock on and release it, the two drivers' order, and watch."""
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: starting the SMC writes its clock and reset registers")
        smc_index_or_die(bar)
        rep["before"] = smc_state(bar)
        smc_start(bar, rep)
        flags = bar.smc_rd(SMC_FIRMWARE_FLAGS_IDX)
        rep["firmware_flags"] = {
            "index": hx(SMC_FIRMWARE_FLAGS_IDX), "value": hx(flags),
            "interrupts_enabled": bool(flags & 1),
            "note": "both drivers wait on INTERRUPTS_ENABLED here (smu_7_0_0_sh_mask.h:2145); "
                    "this records the bit instead of waiting for it"}
        trace = trace_pc(bar, a.ms)
        rep["trace"] = trace
        rep["after"] = smc_state(bar)
        rep["verdict"] = {"clock_on_after": rep["after"]["smc_clock_on"],
                          "firmware_after": rep["after"]["smc_firmware"],
                          "pc_moving_after": rep["after"]["smc_pc_moving"],
                          "range": trace["range"],
                          "note": "no SRAM was written, so what the released SMC fetches is the "
                                  "finding: %s" % trace["range"]}
        if a.out:
            csv_path = a.out + ".csv"
            write_trace_csv(trace, csv_path)
            rep["trace_csv"] = csv_path
            step(rep, "trace written to %s (%d samples)" % (csv_path, trace["count"]))
    run_hw(a, rep, body)


def mode_softreset(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: the soft reset is MMIO only")
        extra = ival(a.srbm_extra)
        unnamed = extra & ~NAMED_SRBM_BITS
        if unnamed:
            raise Refused("--srbm-extra 0x%x holds unnamed SRBM_SOFT_RESET bits "
                          "(the named set is BIF 0x2, R0PLL 0x10, DC 0x20, GRBM 0x100, "
                          "HDP 0x200, IH 0x400, MC 0x800, ROM 0x4000, SEM 0x8000, "
                          "SMU 0x10000, VMC 0x20000, TST 0x200000, REGBB 0x400000, "
                          "ORB 0x800000, VCE 0x1000000, over the DMA pair 0x00100040)"
                          % unnamed)
        if extra:
            rep["srbm_bits"] = hx(S_SRBM_BITS | extra)
            rep["srbm_extra"] = hx(extra)
            rep["srbm_extra_names"] = srbm_bit_names(extra)
            step(rep, "SRBM_SOFT_RESET bits added to the DMA pair: %s (mask %s); the pulse is %s"
                      % (", ".join(rep["srbm_extra_names"]), hx(extra),
                         hx(S_SRBM_BITS | extra)))
        rep["smc_before"] = smc_state(bar)
        rep["witness_before"] = wedge_witness(bar)
        quiesce(bar, rep)
        pulse(bar, S_GRBM_SOFT_RESET, S_GRBM_BITS, rep, "GRBM_SOFT_RESET")
        pulse(bar, S_SRBM_SOFT_RESET, S_SRBM_BITS | extra, rep, "SRBM_SOFT_RESET")
        smc_halt(bar)
        step(rep, "SMC reset and clock disable (MMIO only, no config write)")
        time.sleep(0.05)
        rep["witness_after"] = wedge_witness(bar)
        rep["smc_after"] = smc_state(bar)
        live_after = record_liveness_after(bar, rep)
        after = rep["witness_after"]
        rep["verdict"] = {
            "mmio_live_after": live_after,
            "cp_stat_cleared": int(after["cp_stat"], 16) == 0,
            "cpf_busy_cleared": (int(after["cpf_status"], 16) & 0x3) == 0,
            "stalled_cleared": all(int(after["stalled%d" % i], 16) == 0 for i in (1, 2, 3)),
            "smc_running_after": rep["smc_after"]["smc_running"],
        }
    run_hw(a, rep, body)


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


def baco_caps(bar):
    strap = bar.rd(FUSESTRAP0)
    return {"baco_cntl": hx(bar.rd(BACO_CNTL)), "fusestrap0": hx(strap),
            "fusestrap_px_capable": bool(strap & 2)}


def baco_engine(bar, table, watch=None):
    """common_baco.c's baco_cmd_handler over one table, with the failing row
    named. WRITE: value << shift. READMODIFYWRITE: (data & ~mask) |
    (value << shift). WAITFOR: (data & mask) == value within BACO_WAIT_S
    one-ms sleeps, whatever timeout the table carries. DELAY_MS: the same
    one-ms sleep, cut into one-ms steps so the PWRGOOD watch samples through the
    delay instead of jumping over it. When a watch is passed, BACO_CNTL is
    sampled once per row, once per WAITFOR poll, and once per delay step."""
    for i, row in enumerate(table):
        off = row["mm"] * 4
        cmd = row["cmd"]
        if watch is not None:
            watch["samples"].append((time.monotonic(), bar.rd(BACO_CNTL)))
        mask, shift, val = row["mask"], row["shift"], row["val"]
        if cmd == "CMD_WRITE":
            bar.wr(off, (val << shift) & 0xFFFFFFFF)
        elif cmd == "CMD_READMODIFYWRITE":
            data = bar.rd(off)
            bar.wr(off, ((data & ~mask) | ((val << shift) & 0xFFFFFFFF)) & 0xFFFFFFFF)
        elif cmd == "CMD_WAITFOR":
            started = time.monotonic()
            deadline = started + BACO_WAIT_S
            ok, read = False, None
            while time.monotonic() < deadline:
                read = bar.rd(off)
                if (read & mask) == val:
                    ok = True
                    break
                if watch is not None:
                    watch["samples"].append((time.monotonic(), bar.rd(BACO_CNTL)))
                time.sleep(0.001)
            if watch is not None:
                # The row's own cost, against the bound BACO_WAIT_S: the reviewer's record
                # asks for every wait's elapsed time beside its bound, so a table that
                # completed only just inside five seconds is visible as such.
                watch.setdefault("waits", []).append(
                    {"row": i, "reg": row["mm_name"], "elapsed_s": round(time.monotonic() - started, 6),
                     "bound_s": BACO_WAIT_S, "ok": ok,
                     "last_read": hx(read) if read is not None else None})
            if not ok:
                return False, {"row": i, "cmd": cmd, "mm": "0x%04x" % row["mm"],
                               "reg": row["mm_name"], "mask": "0x%08x" % mask,
                               "mask_name": row["mask_name"],
                               "expected": "0x%x" % val,
                               "last_read": hx(bar.rd(off))}
        elif cmd == "CMD_DELAY_MS":
            time.sleep(row["timeout"] / 1000)
        else:
            return False, {"row": i, "cmd": cmd, "error": "unknown command"}
    return True, {}


PWRGOOD_BITS = (("pwrgood_bf", 0x200), ("pwrgood_gpio", 0x400),
                ("pwrgood_mem", 0x800), ("pwrgood_dvo", 0x1000),
                ("baco_mode", 0x40))


def summarize_pwrgood(samples):
    """The witness the electrical question is decided by: did POWER_OFF ever take
    a PWRGOOD bit down. `samples` carries (clock, BACO_CNTL-value) pairs taken
    through the tables — once per row, and once per one-ms WAITFOR poll, which is
    where a regulator verdict is decided; per bit field the count that read clear
    and the index of the first clear read is the answer, never a return code. The
    realized cadence is the mean gap, so a reader can judge the density the answer
    was seen through. baco_mode rides along, since a table run's only chip-owned
    bit belongs in the same record."""
    out = {"samples": len(samples)}
    if not samples:
        out["note"] = "no sample was taken"
        return out
    gaps = [b - a for (a, _), (b, _) in zip(samples, samples[1:])]
    if gaps:
        out["gap_mean_s"] = round(sum(gaps) / len(gaps), 6)
    for name, mask in PWRGOOD_BITS:
        clear = [i for i, (_, v) in enumerate(samples) if not v & mask]
        out[name] = {"clear": len(clear),
                     "first_clear_sample": clear[0] if clear else None}
    return out


def mode_baco(a, rep):
    def body(dev, bar):
        if not rep["mmio_live"]:
            raise Refused("BAR5 not live: BACO drives the chip's clock and power state machines")
        record_smc_witnesses(bar, rep, "smc_before")
        in_baco = bool(bar.rd(BACO_CNTL) & BACO_MODE)
        rep["in_baco_before"] = in_baco
        rep["caps_before"] = baco_caps(bar)
        stage = {"enter": [("enter", "enter_baco_tbl")],
                 "exit": [("exit", "exit_baco_tbl"), ("clean", "clean_baco_tbl")],
                 "cycle": [("enter", "gpio_tbl"), ("enter", "enable_fb_req_rej_tbl"),
                           ("enter", "use_bclk_tbl"), ("enter", "turn_off_plls_tbl"),
                           ("enter", "enter_baco_tbl"),
                           ("exit", "exit_baco_tbl"),
                           ("clean", "clean_baco_tbl")]}[a.baco_action]
        if in_baco and a.baco_action != "exit":
            rep["skipped"] = "BACO_MODE says the chip is already in BACO"
            return
        failed = None
        watch = {"samples": []}
        for kind, tname in stage:
            if kind == "exit":
                step(rep, "20 ms regulator gap before the exit sequence")
                time.sleep(0.020)
            started = time.monotonic()
            ok, info = baco_engine(bar, BACO_TABLES[tname], watch)
            # a list, because a cycle runs five enter tables and each keeps its own verdict
            rep.setdefault("stages", []).append(
                {"kind": kind, "table": tname, "ok": ok,
                 "elapsed_s": round(time.monotonic() - started, 6),
                 "baco_cntl_after": hx(bar.rd(BACO_CNTL)), **info})
            step(rep, "%s: %s %s" % (kind, tname, "ok" if ok else "REFUSED at row %s" % info.get("row")))
            if not ok:
                failed = (kind, info)
                break
        rep["pwrgood_watch"] = summarize_pwrgood(watch["samples"])
        rep["pwrgood_waits"] = watch.get("waits", [])
        if a.out and watch["samples"]:
            with open(a.out + ".pwrgood.csv", "w") as fh:
                fh.write("sample,value\n")
                for j, (_, value) in enumerate(watch["samples"]):
                    fh.write("%d,%s\n" % (j, hx(value)))
        if failed is None:
            time.sleep(0.05)
        live_after = record_liveness_after(bar, rep)
        if live_after:
            rep["in_baco_after"] = bool(bar.rd(BACO_CNTL) & BACO_MODE)
            rep["caps_after"] = baco_caps(bar)
            rep["smc_after"] = smc_state(bar)
        if failed is not None:
            rep["verdict"] = {"baco_refused": True, "failed_stage": failed[0],
                              "detail": failed[1]}
        else:
            state_after = rep["in_baco_after"]
            if a.baco_action == "cycle":
                rep["verdict"] = {"baco_completed": (in_baco is False and state_after is False)}
            elif a.baco_action == "enter":
                rep["verdict"] = {"entered_baco": state_after is True}
            else:
                rep["verdict"] = {"left_baco": state_after is False}
    run_hw(a, rep, body)


def mode_smc_image(a, rep):
    """Read the SMC's image region through the indirect port and say whether it is stable and non-blank.

    D3 measured the SRAM against hawaii_smc.bin and found no alignment: the only sixteen-byte coincidences are a
    repeated instruction word, and the best shift agrees on thirteen percent of bytes. So the file is not a byte
    image of what the SMC runs, and a compare cannot be built on it. What can be checked is that the region
    answers, answers the same way twice, and is neither all-zero nor all-ones, which is what a card with no image
    or a dead index path looks like.
    """
    dev = Dev(a.sysfs_root, a.bdf)
    bar = Bar(os.path.join(dev.path, "resource5"))
    try:
        def span():
            return b"".join(struct.pack("<I", bar.smc_rd(4 * i)) for i in range(64))
        first, second = span(), span()
        digest = hashlib.sha256(first).hexdigest()
        rep["smc_image"] = {"at": "0x00000000", "bytes": len(first), "stable": first == second,
                            "blank_zero": first == b"\x00" * len(first),
                            "blank_ones": first == b"\xff" * len(first),
                            "digest": digest, "first_words": [hx(w) for w in struct.unpack("<8I", first[:32])]}
    finally:
        bar.close()


def mode_smc_sram(a, rep):
    """Read a region of the SMC's SRAM at an address, hash it, and compare it with a file.

    The diagnosis after the soak's c04 failure asks whether BACO keeps the SMC's SRAM and
    whether the previous guest's ending changes it. This mode is the read-only instrument for
    that question: it walks the indirect port word by word from the given address, records the
    digest and the first words, and compares the region with a file when one is named. It
    writes nothing to the card.
    """
    dev = Dev(a.sysfs_root, a.bdf)
    bar = Bar(os.path.join(dev.path, "resource5"))
    clock_before = None
    try:
        if a.smc_clock_on:
            clock_before = bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0)
            if clock_before == 0xFFFFFFFF:
                raise Refused("the SMC clock register answers all ones (dead indirect path): "
                              "refusing to read noise as an image")
            if clock_before & 1:
                bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
                bar.wr(SMC_IND_DATA, clock_before & ~1)
                time.sleep(0.01)
        n = max(4, a.smc_bytes)
        words = [bar.smc_rd(a.smc_addr + 4 * i) for i in range(n // 4)]
        data = b"".join(struct.pack("<I", w) for w in words)
        if a.smc_raw:
            with open(a.smc_raw, "wb") as fh:
                fh.write(data)
        out = {"at": hx(a.smc_addr), "bytes": len(data),
               "digest": hashlib.sha256(data).hexdigest(),
               "first_words": [hx(w) for w in words[:16]],
               "all_zero": data == b"\x00" * len(data),
               "all_ones": data == b"\xff" * len(data)}
        if a.smc_clock_on:
            out["clock_toggled"] = True
            out["clock_before"] = hx(clock_before)
        if a.smc_compare:
            try:
                ref = open(a.smc_compare, "rb").read()
            except OSError as e:
                ref = None
                out["compare"] = {"file": a.smc_compare, "error": str(e)}
            if ref is not None:
                pref = data[:len(ref)]
                matches = sum(1 for x, y in zip(pref, ref) if x == y)
                first = next((i for i, (x, y) in enumerate(zip(pref, ref)) if x != y), None)
                out["compare"] = {"file": a.smc_compare, "file_bytes": len(ref),
                                  "equal_bytes": matches, "first_diff": first,
                                  "equal": data[:len(ref)] == ref}
        rep["smc_sram"] = out
    finally:
        if clock_before is not None and clock_before & 1:
            bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
            bar.wr(SMC_IND_DATA, clock_before)
            rep.setdefault("smc_sram", {})["clock_after"] = hx(bar.smc_rd(SMC_SYSCON_CLOCK_CNTL_0))
        bar.close()


def mode_snap(a, rep):
    regs = load_regs(a.regs)

    def body(dev, bar):
        # An indirect read addresses a window, so a snap that uses one leaves it as it
        # found it: save the SMC index before anything is read, restore it at the end.
        # Bar.pcie_rd saves and restores the PCIE index around each of its own reads.
        saved_idx = bar.rd(SMC_IND_INDEX) if any("smc" in r for r in regs) else None
        rep["config_hex"] = dev.cfg_bytes(256).hex()
        if rep["mmio_live"]:
            rep["smc"] = smc_state(bar)
        out, out2 = {}, {}
        for r in regs:
            if r["tier"] == 2 and not a.tier2:
                continue
            entry = {"domain": r["domain"], "tier": r["tier"], "value": hx(read_reg(bar, r))}
            (out if r["tier"] == 1 else out2)[r["name"]] = entry
        if saved_idx is not None:
            bar.wr(SMC_IND_INDEX, saved_idx)
            rep["smc_index_restored"] = bar.rd(SMC_IND_INDEX) == saved_idx
        rep["regs"] = out
        if a.tier2:
            rep["regs_tier2"] = out2
            step(rep, "read %d tier 1 and %d tier 2 registers" % (len(out), len(out2)))
        else:
            step(rep, "read %d tier 1 registers (the tier 2 witnesses wait for --tier2)" % len(out))
        acc = out.get("SMC_IND_ACCESS_CNTL")
        if acc and ival(acc["value"]) & AUTO_INCREMENT_IND_0:
            rep["smc_auto_increment"] = (
                "SMC_IND_ACCESS_CNTL reads %s: AUTO_INCREMENT_IND_0 is set, so the SMC index "
                "steps forward on its own after every data read and the indirect values in this "
                "snap are not the registers they name. radeon clears the bit for single accesses "
                "(ci_smc.c:42) and sets it only for a burst (ci_smc.c:230)." % acc["value"])
            step(rep, rep["smc_auto_increment"])
        if a.mark:
            if not rep["mmio_live"]:
                raise Refused("--mark refused: BAR5 not live")
            for r in regs:
                if "sentinel" not in r or (r["tier"] == 2 and not a.tier2):
                    continue
                dest = out if r["tier"] == 1 else out2
                bar.wr(r["off"], r["sentinel"])
                rb = bar.rd(r["off"])
                dest[r["name"]].update({"sentinel": hx(r["sentinel"]),
                                       "orig": dest[r["name"]]["value"],
                                       "marked": rb == r["sentinel"],
                                       "readback": hx(rb)})
    run_hw(a, rep, body)


def mode_unmark(a, rep):
    regs = {r["name"]: r for r in load_regs(a.regs)}
    with open(a.pre) as f:
        pre = json.load(f)

    def body(dev, bar):
        if not rep["mmio_live"]:
            rep["unmark"] = "skipped: BAR5 not live (nothing can be restored)"
            return
        # The restore is the safety action; a dead SMC index is recorded, not
        # refused, so a sentinel is never left behind for the next boot.
        rep["smc"] = smc_state(bar)
        res = {}
        marked = [(name, e) for field in ("regs", "regs_tier2")
                  for name, e in pre.get(field, {}).items() if e.get("marked")]
        for name, e in marked:
            r = regs[name]
            cur = bar.rd(r["off"])
            if cur == ival(e["sentinel"]):
                bar.wr(r["off"], ival(e["orig"]))
                res[name] = "restored %s" % e["orig"]
            else:
                res[name] = "not needed (now %s)" % hx(cur)
        rep["unmark"] = res
    run_hw(a, rep, body)


def classify(fresh, dirty, after, e_dirty):
    if e_dirty.get("marked"):
        return "cleared" if after != ival(e_dirty["sentinel"]) else "kept"
    base = ival(e_dirty.get("orig", e_dirty["value"]))
    if fresh is None:
        return "no-fresh-ref"
    if fresh == base:
        return "no-signal"
    if after == fresh:
        return "restored"
    if after == base:
        return "kept"
    return "changed-other"


def diff_set(F, D, A, field):
    """Per-register and per-domain verdict for one tier's readings, keyed on the
    report field that holds them ("regs", or "regs_tier2" for a wide snap)."""
    per, dom = {}, {}
    for name, ed in D.get(field, {}).items():
        f = F.get(field, {}).get(name)
        af = A.get(field, {}).get(name)
        if af is None:
            continue
        c = classify(ival(f["value"]) if f else None, None, ival(af["value"]), ed)
        per[name] = {"domain": ed["domain"], "fresh": f["value"] if f else None,
                     "dirty": ed.get("orig", ed["value"]), "after": af["value"], "class": c}
        dom.setdefault(ed["domain"], []).append(c)
    verdict = {}
    for d, cs in dom.items():
        ev = [c for c in cs if c in ("cleared", "restored", "kept", "changed-other")]
        good = sum(c in ("cleared", "restored") for c in ev)
        if not ev:
            verdict[d] = "no-evidence"
        elif good == len(ev):
            verdict[d] = "cleared"
        elif good == 0:
            verdict[d] = "untouched"
        else:
            verdict[d] = "partial %d/%d" % (good, len(ev))
    return per, verdict


def mode_diff(a, rep):
    F, D, A = (json.load(open(p)) for p in (a.fresh, a.dirty, a.after))
    per, verdict = diff_set(F, D, A, "regs")
    cd = bytes.fromhex(D.get("config_hex", "")) if D.get("config_hex") else b""
    ca = bytes.fromhex(A.get("config_hex", "")) if A.get("config_hex") else b""
    rep["config_bytes_changed"] = [hex(i) for i in range(min(len(cd), len(ca))) if cd[i] != ca[i]]
    rep["smc"] = {"dirty": D.get("smc"), "after": A.get("smc")}
    rep["registers"] = per
    rep["domains"] = verdict
    if D.get("regs_tier2") and A.get("regs_tier2"):
        per2, verdict2 = diff_set(F, D, A, "regs_tier2")
        rep["registers_tier2"] = per2
        rep["domains_tier2"] = verdict2
        # A tier 2 witness that moved is a candidate for the default set. Promotion is a
        # committed edit of its tier in the regs file, so the wide set stays an evidence
        # question and never silently becomes the set a verdict is reasoned from.
        rep["tier2_changed"] = sorted(n for n, e in per2.items()
                                      if e["class"] not in ("no-signal", "kept"))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["probe", "reset", "softreset", "baco", "snap", "unmark",
                                     "diff", "mirror-probe", "mirror-reset", "mirror-write", "smc-image",
                                     "smc-halt", "smc-start", "pc-trace", "smc-sram"])
    ap.add_argument("--bdf", default="0000:02:00.0")
    ap.add_argument("--regs", help="register list JSON (snap, unmark)")
    ap.add_argument("--mark", action="store_true", help="snap: write sentinels after reading")
    ap.add_argument("--tier2", action="store_true",
                    help="snap: read the tier 2 witnesses too, into regs_tier2; diff compares "
                         "them whenever both sides carry them")
    ap.add_argument("--pre", help="unmark: the marked snap JSON")
    ap.add_argument("--scope", choices=["gfx", "full"], default="gfx",
                    help="reset: QEMU's sequence (gfx) or amdgpu's (full). The scope guard still "
                         "refuses unless the card is already at GFX scope, except an explicit "
                         "--rst-mode clear")
    ap.add_argument("--force", action="store_true",
                    help="reset: run the gfx scope even when the SMC is not running (QEMU would skip)")
    ap.add_argument("--allow-clock-off", action="store_true",
                    help="reset, X1n only: proceed when the SMC clock is off (the SMC was halted "
                         "before the write); requires --scope gfx and --rst-mode keep, records "
                         "forced_over: smc_clock_off, and skips the post-write halt as already_off")
    ap.add_argument("--quiesce", action="store_true",
                    help="reset: run radeon's engine-halt preamble first")
    ap.add_argument("--mc-stop", action="store_true",
                    help="reset, with --quiesce: radeon's evergreen_mc_stop pair after the halts and "
                         "before the config write (BIF_FB_EN to 0, then MC_SHARED_BLACKOUT_CNTL bit 0)"
                         ", each read back")
    ap.add_argument("--no-smc-halt", action="store_true",
                    help="reset, gfx scope: skip the SMC reset and clock disable")
    ap.add_argument("--smc-halt", action="store_true",
                    help="reset, full scope: add the SMC reset and clock disable, which amdgpu's sequence does not do")
    ap.add_argument("--baco-action", choices=["cycle", "enter", "exit"], default="cycle")
    ap.add_argument("--srbm-extra", default="0x0",
                    help="softreset: named SRBM_SOFT_RESET bits to add (hex), ORed over "
                         "the DMA pair 0x00100040 (MC 0x800, HDP 0x200, GRBM 0x100, SEM 0x8000, "
                         "ROM 0x4000, SMU 0x10000, BIF 0x2); every bit in the mask is named in "
                         "the report, and an unnamed bit is refused")
    ap.add_argument("--poll-ms", type=int, default=250)
    ap.add_argument("--rung-watch", action="store_true",
                    help="reset: the revised ladder's in-window reads only (SMC counter at 1 ms, BIF_SCRATCH0 "
                         "and CONFIG_MEMSIZE each round), which is what the withdrawal of the six witnesses "
                         "permits")
    ap.add_argument("--pattern-test", action="store_true",
                    help="reset: after the halt, write a pattern to SCRATCH_REG0, read it back, restore it")
    ap.add_argument("--completion-watch", action="store_true",
                    help="reset: replace the posting poll with brief v4's witness round-robin (W0-W6 "
                         "every round, W7 at 1 ms, W8 at 5 ms) and report each witness's first change. "
                         "Absent, the sequence is byte-for-byte the earlier behaviour.")
    ap.add_argument("--hold", metavar="SPEC",
                    help="with --completion-watch: fixed:<ms> samples for that long then halts; "
                         "gated:<settle_ms>:<timeout_ms> samples until every signal witness has "
                         "completed, then settle_ms more, and halts anyway at timeout_ms")
    ap.add_argument("--complete", metavar="REG",
                    help="reset: after the write, sample this marked sentinel and MC_SEQ_SUP_CNTL RUN "
                         "every 1 ms until both are clear. Measurement only: the halt still follows the "
                         "policy hold, so the distribution is gathered before the hold is changed.")
    ap.add_argument("--complete-ms", type=int, default=2000,
                    help="reset with --complete: how long to keep sampling before reporting a timeout")
    ap.add_argument("--ms", type=int, default=200,
                    help="pc-trace, smc-start: the trace window in milliseconds, sampled every 1 ms")
    ap.add_argument("--pc-trace", action="store_true",
                    help="reset: sample the SMC program counter 5 ms before the write, 500 ms after "
                         "it, and 50 ms after the halt when one is planned (the run takes longer). "
                         "Trial rows only; the acceptance path stays untraced")
    ap.add_argument("--rst-mode", choices=["keep", "set", "clear"], default="keep",
                    help="reset, gfx scope: what to do with RCU_MISC_CTRL bit 1, the scope bit. keep "
                         "is QEMU's rule (flip it when misc bit 1 equals fuse bit 6, and leave the "
                         "flipped value); set and clear write it and do not compare the fuse, with "
                         "the original written back after the poll. The scope at the write is "
                         "checked; clear is the only path that may record full")
    ap.add_argument("--fresh")
    ap.add_argument("--dirty")
    ap.add_argument("--after")
    ap.add_argument("--smc-addr", type=lambda x: int(x, 0), default=0x20000,
                    help="smc-sram: the SMC SRAM byte address to read from")
    ap.add_argument("--smc-bytes", type=lambda x: int(x, 0), default=0x20000,
                    help="smc-sram: how many bytes to read")
    ap.add_argument("--smc-clock-on", action="store_true",
                    help="smc-sram: enable the SMC clock for the read and restore it after "
                         "(with the clock off the indirect port answers noise, not SRAM)")
    ap.add_argument("--smc-compare", help="smc-sram: a file to compare the region with")
    ap.add_argument("--smc-raw", help="smc-sram: write the raw region bytes here")
    ap.add_argument("--label", help="free text recorded in the report (trial id)")
    ap.add_argument("--out")
    ap.add_argument("--sysfs-root", default="/", help=argparse.SUPPRESS)
    a = ap.parse_args()
    rep = {"tool": "hawaii_cfg_reset.py v2.5", "mode": a.mode, "bdf": a.bdf, "label": a.label,
           "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "kernel": os.uname().release, "steps": []}
    code = 0
    try:
        if a.mode in ("snap", "unmark") and not a.regs:
            raise Refused("--regs is required")
        if a.mode == "unmark" and not a.pre:
            raise Refused("--pre is required")
        if a.mode == "diff" and not (a.fresh and a.dirty and a.after):
            raise Refused("--fresh, --dirty and --after are required")
        {"probe": mode_probe, "reset": mode_reset, "softreset": mode_softreset,
         "baco": mode_baco, "snap": mode_snap, "unmark": mode_unmark,
         "smc-image": mode_smc_image, "diff": mode_diff, "mirror-probe": mode_mirror_probe,
         "mirror-reset": mode_mirror_reset, "mirror-write": mode_mirror_write,
         "smc-halt": mode_smc_halt, "smc-start": mode_smc_start,
         "pc-trace": mode_pc_trace, "smc-sram": mode_smc_sram}[a.mode](a, rep)
        if "STOP" in rep:
            code = 3
    except Refused as e:
        rep["refused"] = str(e)
        code = 2
    except CardGone as e:
        rep["STOP"] = str(e)
        code = 3
    except Exception as e:
        rep["error"] = "%s: %s" % (type(e).__name__, e)
        code = 1
    txt = json.dumps(rep, indent=2)
    print(txt)
    if a.out:
        with open(a.out, "w") as f:
            f.write(txt + "\n")
    sys.exit(code)


if __name__ == "__main__":
    main()
