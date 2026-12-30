#!/usr/bin/env python3
"""dpm_table.py - which clock levels did the driver hand the SMC? (plan/0012#the-power-management-boots)

The driver builds the SMC's DPM table and uploads it to SRAM; the run's `smc-after.bin` holds that
SRAM. The firmware header at 0x20000 points to the table (+0x34). The layout is radeon's
smu7_discrete.h (SMU7_Discrete_DpmTable); the SMC is big-endian, and `smc-after.bin` stores each word
as the register read returned it, so a packed byte field reads from the word's high end.

The expected clocks are this card's ROM (`290x-vbios.rom`, PowerPlayInfo): amdgpu's idle and boost
levels are its first and last. A table with these levels shows what the driver asked for. It does
not show the SMC changing level; `clock_sampler.py` reads that.

Usage: dpm_table.py <smc-after.bin> [--json]
       Exit 0 the ROM's clocks are there with voltages set, 1 they are not, 2 an input error.
"""
import argparse
import json
import struct
import sys

BASE, TABLE_PTR = 0x20000, 0x20034
SCLK = [30000, 51600, 75600, 87300, 92500, 97300, 101600, 104000]    # 10 kHz
MCLK = [15000, 130000]
COUNTS, GRAPHICS, GRAPHICS_SIZE = 0x10C, 0x128, 0x38
MEMORY, MEMORY_SIZE = GRAPHICS + 8 * GRAPHICS_SIZE + 0x48, 0x48      # past MemoryACPILevel
LINK, LINK_SIZE = MEMORY + 6 * MEMORY_SIZE, 0x10
LINK_SPEED = {0: 2.5, 1: 5.0, 2: 8.0}                                 # PcieGenSpeed, GT/s
LINK_WIDTH = {1: 1, 2: 2, 3: 4, 4: 8, 5: 12, 6: 16}                   # PcieLaneCount, radeon's lane code
VOLTAGE_SCALE = 4


def decode(blob):
    words = struct.unpack("<%dI" % (len(blob) // 4), blob[:len(blob) // 4 * 4])

    def at(addr):
        i = (addr - BASE) // 4
        if addr % 4 or not 0 <= i < len(words):
            raise ValueError("SMC address %#x is outside the image" % addr)
        return words[i]

    table = at(TABLE_PTR)
    counts = struct.pack(">I", at(table + COUNTS))
    if counts[0] > 8 or counts[1] > 6:
        raise ValueError("no DPM table at %#x: %d graphics levels, %d memory levels"
                         % (table, counts[0], counts[1]))
    g = [table + GRAPHICS + i * GRAPHICS_SIZE for i in range(counts[0])]
    m = [table + MEMORY + i * MEMORY_SIZE for i in range(counts[1])]
    link = [struct.pack(">I", at(table + LINK + i * LINK_SIZE)) for i in range(min(counts[2], 8))]
    return {"table": table, "link_levels": counts[2],
            "links": [{"gts": LINK_SPEED.get(b[0]), "lanes": LINK_WIDTH.get(b[1])} for b in link],
            "graphics": [{"clock": at(a + 0xC), "mv": at(a + 4) / VOLTAGE_SCALE} for a in g],
            "memory": [{"clock": at(a + 0x10), "mv": at(a) / VOLTAGE_SCALE} for a in m]}


def judge(d):
    for kind, want in (("graphics", SCLK), ("memory", MCLK)):
        got = [x["clock"] for x in d[kind]]
        if got != want:
            return False, "%s clocks are %s, the ROM's are %s" % (kind, got, want)
        if not all(700 <= x["mv"] <= 1300 for x in d[kind]):
            return False, "a %s level has no usable voltage: %s" % (kind, [x["mv"] for x in d[kind]])
    return True, "the ROM's clocks, each with a voltage"


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv[1:])
    try:
        d = decode(open(a.image, "rb").read())
    except OSError as e:
        print("input error: %s" % e, file=sys.stderr)
        return 2
    except ValueError as e:
        print("verdict: NO TABLE (%s)" % e)
        return 1
    ok, why = judge(d)
    if a.json:
        print(json.dumps(dict(d, ok=ok, reason=why)))
    else:
        for kind in ("graphics", "memory"):
            for i, x in enumerate(d[kind]):
                print("%-8s %d  %4d MHz  %7.2f mV" % (kind, i, x["clock"] // 100, x["mv"]))
        for i, x in enumerate(d["links"]):
            print("link     %d  %s GT/s x%s" % (i, x["gts"], x["lanes"]))
        print("verdict: %s (%s)" % ("LEVELS PRESENT" if ok else "LEVELS DIFFER", why))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
