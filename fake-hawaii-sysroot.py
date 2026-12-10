#!/usr/bin/env python3
"""
fake-hawaii-sysroot.py - build a fake sysfs tree for dry-running
hawaii_cfg_reset.py through its --sysfs-root switch, so that no mode is first
exercised on the card.

Usage: fake-hawaii-sysroot.py DEST [options]

The tree holds one Hawaii at 0000:02:00.0 the way the live card presents after
a cold boot: config identity 1002:67b0, COMMAND 0x0142 (memory decode on), reset_method bus, the
vfio-pci driver link, IOMMU group 17, an empty vfio-dev directory, an empty
proc directory, and a 256 KB resource5 file. Power control reads on and the
power state D0, because a static file cannot model the D3hot to D0 transition
the tool asks for; that gate is therefore never exercised here.

resource5 is a flat file, so it has no indirect registers: every SMC index
returns the one dword at 0x204, which starts at 0x00020102. The tool reads
that as a running SMC (clock bit 0 clear, program counter 0x20102) and as a
satisfied SPLL change wait (bit 1 set). Fuse bit 6 and misc bit 1 then
compare unequal and the gfx scope does not toggle. BIF_RESET_EN at 0x5208 holds
0xabc906d8, what the live card holds powered and in D0, because that register
is the tool's BIF-path gate and every mode must pass it here. CONFIG_MEMSIZE
holds 0x40000000, so the two witnesses agree on a posted card. Nothing else is
pre-set: every BACO wait on a bit the chip itself sets (BACO_MODE, PWRGOOD,
RCU_BIF_CONFIG_DONE) stays unsatisfied, so a dry-run of the baco cycle stops,
bounded, at the first such wait and names the row. That bound is the property
worth seeing offline.

Options:
  --smc-stopped     0x204 reads 0x00020103 (clock bit set): the gfx scope refuses
  --smc-rom         0x204 reads 0x000032bc: the clock runs, the counter is in the
                    boot ROM, which is what QEMU's quirk skips; the scratch bit
                    is set, the real X1 read
  --baco-fresh      CONFIG_MEMSIZE set but BIOS_SCRATCH_7 clear, the post-BACO
                    bytes: core-fresh, BIF-kept, the state the old posted test
                    misnamed
  --toggle          0x204 reads 0x00020142: fuse bit 6 equals misc bit 1
  --mmio-dead       CONFIG_MEMSIZE and every register read 0xffffffff
  --unposted        a live BIF path over CONFIG_MEMSIZE 0: the posted witness
                    says no and the path witness says yes, the state the
                    executor trials run in
  --smc-index-dead  0x204 reads 0xffffffff: the indirect path answers nothing, while
                    the MMIO witnesses stay live
  --card-gone       the config identity reads ffff:ffff
  --holder PID      a fake process PID holding /dev/vfio/17 (repeatable)
"""
import argparse
import importlib.util
import struct
from pathlib import Path

BAR5_SIZE = 0x40000
BDF = "0000:02:00.0"
# what the live card holds in BIF_RESET_EN powered and in D0 (the tool's gate
# witness, bif_4_1_d.h:916 mmBIF_RESET_EN 0x1482 x4 = byte 0x5208)
BIF_RESET_EN_KNOWN = 0xabc906d8


def tool():
    spec = importlib.util.spec_from_file_location(
        "hcr", Path(__file__).with_name("hawaii_cfg_reset.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def put(mem, off, val):
    struct.pack_into("<I", mem, off, val)


def build(dest, smc_stopped=False, toggle=False, mmio_dead=False, unposted=False,
          smc_rom=False, smc_index_dead=False, card_gone=False, baco_fresh=False, holders=()):
    hcr = tool()
    dev = Path(dest) / "sys/bus/pci/devices" / BDF
    dev.mkdir(parents=True)
    cfg = bytearray(256)
    ident = b"\xff\xff" if card_gone else b"\x02\x10"
    cfg[0:2] = ident
    cfg[2:4] = ident if card_gone else b"\xb0\x67"
    # Memory decode is on in the default fixture, because a BAR read needs it: without it every read is
    # all-ones, which the tool now refuses by name rather than reporting as a dead card.
    struct.pack_into("<H", cfg, hcr.PCI_COMMAND, 0x0142)
    (dev / "config").write_bytes(bytes(cfg))
    (dev / "power").mkdir()
    (dev / "power/control").write_text("on\n")
    (dev / "power_state").write_text("D0\n")
    (dev / "reset_method").write_text("bus\n")
    (dev / "driver").symlink_to("../../../../bus/pci/drivers/vfio-pci")
    (Path(dest) / "kernel/iommu_groups/17").mkdir(parents=True)
    (dev / "iommu_group").symlink_to("../../../../kernel/iommu_groups/17")
    (dev / "vfio-dev").mkdir()
    mem = bytearray([0xFF] * BAR5_SIZE) if mmio_dead else bytearray(BAR5_SIZE)
    if not mmio_dead:
        put(mem, hcr.BIF_RESET_EN, BIF_RESET_EN_KNOWN)
        # BIOS_SCRATCH_7 carries the posted test amdgpu runs on CIK+ (bit 0x200): a card a
        # guest ran carries the option ROM's flag (`0x00030300`, the executor trials' after
        # value), the pair's refused X1 specimen carried `0x00120300` with bit 9 set, and the
        # post-BACO card carries zero (BACO's clean table). memsize stays per option.
        if baco_fresh:
            put(mem, hcr.BIOS_SCRATCH_7, 0x00000000)
        elif not smc_rom and not unposted:
            put(mem, hcr.BIOS_SCRATCH_7, 0x00030300)
        elif smc_rom:
            put(mem, hcr.BIOS_SCRATCH_7, 0x00120300)
        else:
            put(mem, hcr.BIOS_SCRATCH_7, 0x00000000)
        if not unposted:
            put(mem, hcr.CONFIG_MEMSIZE, 0x40000000)
        put(mem, hcr.SMC_IND_DATA,
            0x00020142 if toggle else 0x00020103 if smc_stopped
            else 0x000032bc if (smc_rom or baco_fresh) else 0xFFFFFFFF if smc_index_dead else 0x00020102)
    (dev / "resource5").write_bytes(bytes(mem))
    proc = Path(dest) / "proc"
    proc.mkdir()
    for pid in holders:
        fd = proc / str(pid) / "fd"
        fd.mkdir(parents=True)
        (fd / "3").symlink_to("/dev/vfio/17")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dest")
    ap.add_argument("--smc-stopped", action="store_true")
    ap.add_argument("--smc-rom", action="store_true")
    ap.add_argument("--baco-fresh", action="store_true")
    ap.add_argument("--toggle", action="store_true")
    ap.add_argument("--mmio-dead", action="store_true")
    ap.add_argument("--unposted", action="store_true")
    ap.add_argument("--smc-index-dead", action="store_true")
    ap.add_argument("--card-gone", action="store_true")
    ap.add_argument("--holder", action="append", default=[])
    a = ap.parse_args()
    build(a.dest, a.smc_stopped, a.toggle, a.mmio_dead, a.unposted, a.smc_rom,
          a.smc_index_dead, a.card_gone, a.baco_fresh, a.holder)
    print(a.dest)


if __name__ == "__main__":
    main()
