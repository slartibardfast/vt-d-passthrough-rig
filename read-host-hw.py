#!/usr/bin/env python3
"""Read the 290X's registers directly on the host, for the one controlled amdgpu boot.

The card is read through BAR5's sysfs resource, which requires root. vfio-pci leaves an idle
device in D3hot, where the card answers 0xffffffff, so the reader brings it to D0 and puts the power
state back after the read; it also turns memory decode on for the read and restores the command
register. The offsets are the same ones
read-hw-state.py samples through the guest's monitor, so both sides of the init map name the same
registers. `--smc` reads the SMC clock, program counter and firmware flags through the indirect pair
0 (index at 0x200, data at 0x204); `--me-ram N` reads CP_ME_RAM_DATA at successive addresses; on this card the register
returns the write address repeated rather than RAM content, so the load-side check stays the
firmware version readback. Lines are appended to --out in the reader's own format.

Usage: read-host-hw.py --out FILE [--smc] [--me-ram DWORDS] [--device PATH]
"""
import argparse
import datetime
import mmap
import os
import struct
import sys
import time

DEFAULT_DEVICE = "/sys/bus/pci/devices/0000:02:00.0/resource5"
DEFAULT_CONFIG = "/sys/bus/pci/devices/0000:02:00.0/config"
COMMAND = 4
MEMORY_DECODE = 0x2
CAP_POINTER = 0x34
CAP_ID_PM = 0x01


def config_read(config, offset, size):
    config.seek(offset)
    return int.from_bytes(config.read(size), "little")


def config_write(config, offset, size, value):
    config.seek(offset)
    config.write(value.to_bytes(size, "little"))


def power_management(config):
    """The PM capability's PMCSR offset, or None."""
    pointer = config_read(config, CAP_POINTER, 1)
    for _ in range(48):
        if pointer < 0x40 or pointer >= 0x100:
            return None
        cap_id = config_read(config, pointer, 1)
        if cap_id == CAP_ID_PM:
            return pointer + 4
        pointer = config_read(config, pointer + 1, 1)
        if pointer == 0:
            return None
    return None

REGS = [
    ("GRBM_STATUS", 0x8010), ("SRBM_STATUS", 0xE50), ("CP_STAT", 0x8680),
    ("CP_STALLED_STAT2", 0x8678), ("CP_ME_CNTL", 0x86D8), ("CP_CPF_STATUS", 0x821C),
    ("CP_RB0_BASE", 0xC100), ("CP_RB0_CNTL", 0xC104), ("CP_RB0_WPTR", 0xC114),
    ("CP_RB0_RPTR", 0x8700), ("CP_PFP_UCODE_ADDR", 0xC150), ("CP_ME_RAM_RADDR", 0xC158),
    ("CP_ME_RAM_WADDR", 0xC15C), ("RLC_CNTL", 0xC300), ("MC_VM_FB_LOCATION", 0x2024),
]

SMC_IND_INDEX = 0x200
SMC_IND_DATA = 0x204
SMC_CLOCK_CNTL_0 = 0x80000004
SMC_PC_C = 0x80000370
SMC_FIRMWARE_FLAGS = 0x3F800

CP_ME_RAM_RADDR = 0xC158
CP_ME_RAM_DATA = 0xC15C


def read(mm, offset):
    return struct.unpack_from("<I", mm, offset)[0]


def write(mm, offset, value):
    struct.pack_into("<I", mm, offset, value)


def smc_read(mm, index):
    write(mm, SMC_IND_INDEX, index)
    return read(mm, SMC_IND_DATA)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--smc", action="store_true")
    ap.add_argument("--me-ram", type=int, default=0)
    ap.add_argument("--device", default=DEFAULT_DEVICE)
    args = ap.parse_args(argv[1:])

    if not os.access(args.device, os.R_OK | os.W_OK):
        print("FAIL %s is not readable and writable; run as root" % args.device, file=sys.stderr)
        return 2
    # vfio-pci and a driverless device both leave the memory decode off; the card answers
    # 0xffffffff until it is on. The original command register is put back before returning.
    with open(DEFAULT_CONFIG, "r+b", buffering=0) as config:
        original_command = config_read(config, COMMAND, 2)
        config_write(config, COMMAND, 2, original_command | MEMORY_DECODE)
        pmcsr = power_management(config)
        original_power = config_read(config, pmcsr, 2) if pmcsr else None
        if pmcsr:
            config_write(config, pmcsr, 2, original_power & ~0x3)
        time.sleep(0.05)
    try:
        return _read(args)
    finally:
        with open(DEFAULT_CONFIG, "r+b", buffering=0) as config:
            if pmcsr:
                config_write(config, pmcsr, 2, original_power)
            config_write(config, COMMAND, 2, original_command)


def _read(args):
    with open(args.device, "r+b", buffering=0) as handle:
        mm = mmap.mmap(handle.fileno(), 0, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        lines = ["sample", "time %s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")]
        for name, offset in REGS:
            lines.append("reg %s 0x%04X 0x%08X" % (name, offset, read(mm, offset)))
        if args.smc:
            clk = smc_read(mm, SMC_CLOCK_CNTL_0)
            pc = smc_read(mm, SMC_PC_C)
            flags = smc_read(mm, SMC_FIRMWARE_FLAGS)
            lines.append("smc clk=0x%x pc=0x%x flags=0x%x running=%d"
                         % (clk, pc, flags, 1 if (not (clk & 1) and pc >= 0x20100) else 0))
        if args.me_ram:
            write(mm, CP_ME_RAM_RADDR, 0)
            for i in range(args.me_ram):
                lines.append("me_ram %d 0x%08X" % (i, read(mm, CP_ME_RAM_DATA)))
        mm.close()
    with open(args.out, "a") as out:
        out.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
