#!/usr/bin/env python3
"""Generate the x32-to-stageE parity table (plan/0012#the-peer-sites-translated-through-the-three-match-hops).

Every peer site (plan/0004's notes, the plan/0009 hand table) is checked against each
x64 binary in the transplant chain: stock pack3, stageE (the graft base), the C-E
candidate (combined.img's driver), and combined-hawaii-table-full (the peer-parity
build). The generated table replaces blanket claims with per-binary state.
"""
import hashlib
import json
import struct
import sys

STOCK = "work/rea/pack3-x64-ati2mtag.sys"
STAGE_E = "work/rea/stageE-ati2mtag.sys"
COMBINED = "work/candidates/combined-ati2mtag.sys"
TABLE_FULL = "work/candidates/combined-hawaii-table-full.sys"
LINK = "work/candidates/hawaii-link.sys"
TILING = "work/candidates/hawaii-tiling.sys"
FAN = "work/candidates/hawaii-fan.sys"        # the final build
SMC_IMAGE = "fixtures/graft/hawaii_smc.bin"   # 256 bytes of header, then the ucode
DONOR = "fixtures/graft/donor-smc-win7-14.4.bin"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def dword(b, off):
    return struct.unpack_from("<I", b, off)[0]


def main():
    imgs = {}
    for name, path in (("stock", STOCK), ("stageE", STAGE_E),
                       ("combined", COMBINED), ("table-full", TABLE_FULL),
                       ("hawaii-link", LINK), ("hawaii-tiling", TILING), ("hawaii-fan", FAN)):
        imgs[name] = open(path, "rb").read()
    donor = open(DONOR, "rb").read()
    ucode = open(SMC_IMAGE, "rb").read()[256:]
    rows = []

    def stubbed(b):
        # manifest-hawaii-powertune jumps out of the device-ID switch before the compare runs
        return b[0x119D4F] == 0xE9

    def routed(b):
        # manifest-smc-routing puts Hawaii's own image in the driver's normal source buffer (call/0064)
        return b[0x319F20:0x319F20 + len(ucode)] == ucode

    def skipped(b):
        # stage D: the branch before the walk over the memory-bank table always jumps over it. The walk has no
        # other entry, and it holds the only call to the reader at 0xA9BC4.
        return b[0x8EDF3:0x8EDF5] == bytes.fromhex("eb35")

    def own_table(b):
        # AMD's walk, over AMD's table: the pointer at descriptor +0x80 is whole and the walk runs
        return b[0x8EDF3] == 0x74 and struct.unpack_from("<Q", b, 0x226D80)[0] == 0x238970

    def row(item, x64_off, expect, probe, note, replaced=None, unreached=None):
        states = []
        for name, b in imgs.items():
            try:
                there, dead = probe(b), bool(unreached and unreached(b))
                states.append("%s=%s" % (name, "ok,unreached" if there and dead else "ok" if there else
                                         "unreached" if dead else
                                         "replaced" if replaced and replaced(b) else "MISSING"))
            except Exception as e:
                states.append("%s=err" % name)
        rows.append((item, x64_off, expect, " ".join(states), note))

    # 1-2: device records 67B0/67B1 (did at +4, flags byte at +12)
    row("device record 67B0", "0x1F13D0", "did 0x67B0",
        lambda b: dword(b, 0x1F13D0 + 4) == 0x67B0, "stage A edit")
    row("device record 67B1", "0x1F13F0", "did 0x67B1",
        lambda b: dword(b, 0x1F13F0 + 4) == 0x67B1, "stage A edit")
    # the device-ID switch retarget: the peer's sub eax,0x67B0
    row("device-ID switch retarget", "0x119D4F", "2d b0 67 00 00",
        lambda b: b[0x119D4F:0x119D54] == bytes.fromhex("2db0670000"),
        "the switch delta (peer 2.4); stock and stageE carry sub eax,0x6640; "
        "hawaii-link jumps to its power-tuning stub here", stubbed)
    # the 0x67B1 branch fix (peer Test AA): byte at 0x119D5C
    row("67B1 branch fix", "0x119D5C", "peer Test AA byte",
        lambda b: b[0x119D5C] != imgs["stock"][0x119D5C],
        "the branch fix (peer 2.4); compared against stock; past the stub's jump on "
        "hawaii-link", stubbed)
    # tile table PIPE_CONFIG 17 across 32 entries (packed offsets 0x226600..0x226700)
    def tiles(b):
        for i in range(32):
            v = dword(b, 0x226600 + i * 8 + 4)
            if (v >> 6) & 0x1F != 17:
                return False
        return True
    row("tile table PIPE_CONFIG 17", "0x226600", "32 entries",
        tiles, "the tile-table delta (peer 2.1)")
    # capability struct
    row("cap struct 16/4/4/11", "0x226D1C",
        "16/4/4/11",
        lambda b: (dword(b, 0x226D1C), dword(b, 0x226D44),
                   dword(b, 0x226D54), dword(b, 0x226D5C)) == (16, 4, 4, 11),
        "the caps delta (peer 2.2); the first field was read at 0x226D24 until 2026-12-30, which is "
        "another field, 7 in stock, where the peer's stock value is 4")
    # raster SE half
    row("raster SE half", "0x226D64", "0x3A000012",
        lambda b: dword(b, 0x226D64) == 0x3A000012,
        "the raster delta (peer 2.3); packer half left stock")
    row("raster SE-pair half", "0x226D90", "0x2E", lambda b: dword(b, 0x226D90) == 0x2E,
        "PA_SC_RASTER_CONFIG_1, the peer's x86 +0x70; until 2026-12-30 it was put at 0x226D84")
    row("bank table pointer", "0x226D80", "0x238970",
        lambda b: struct.unpack_from("<Q", b, 0x226D80)[0] == 0x238970,
        "its upper half, 0x226D84, held the misplaced 0x2E, so GB_MACROTILE_MODE was never programmed")
    # the SMC slot donor fill
    row("SMC slot donor fill", "0x2E28AB", "donor 100355ef",
        lambda b: sha(b[0x2E28AB:0x2E28AB + len(donor)]) == sha(donor),
        "the slot fill (peer Test H); a DELTA, not part of any base; "
        "hawaii-link carries Hawaii's image in the source buffer instead", routed)
    # the descriptor redirect - a DELTA from stageE, not part of it
    row("descriptor redirect P1", "0x8EDF5", "lea 0x303728",
        lambda b: b[0x8EDF5:0x8EDFC] == bytes.fromhex("4c8d2d2c3f2600"),
        "a delta on top of stageE (combined = stageE + this, proven by diff). The redirect stood in for the bank "
        "table whose pointer the base had broken", own_table, unreached=skipped)
    row("reader P2", "0xA9BCC", "mov rax,r13; nop; nop",
        lambda b: b[0xA9BCC:0xA9BD1] == bytes.fromhex("4c89e89090"),
        "a delta on top of stageE; its only caller is the walk over the bank table", own_table, unreached=skipped)
    p3 = {}
    for name, b in imgs.items():
        p3[name] = b[0xA9BD1:0xA9BD7].hex()
    rows.append(("reader P3 value site", "0xA9BD1",
                 "combined 488d4008 | table-full 488d4012",
                 " ".join("%s=%s" % (n, v) for n, v in p3.items()),
                 "TWO variants in the record's own builds: the plan/0007 spec "
                 "wrote +0x08, the plan/0009 parity table +0x12"))
    # checksum
    rows.append(("PE checksum", "-", "-",
                 " ".join("%s=%s" % (n, sha(b)[:12]) for n, b in imgs.items()),
                 "every binary carries its own"))

    print("item\tx64_offset\texpected\tstate\tnote")
    for r in rows:
        print("\t".join(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
