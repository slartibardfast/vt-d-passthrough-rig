#!/usr/bin/env python3
"""register-census.py - census of the miniport's register access sites.

The XP x64 miniport (`ati2mtag.sys`) reaches device registers three ways:

  * direct MMIO through the VideoPort register/port accessors (`VideoPortReadRegisterUlong`,
    `VideoPortWriteRegisterUlong`, ...) off the register aperture base;
  * one SMN-indirect pair: `FUN_000e84fc(hwmgr, space, index)` writes `index` to the slot at
    `space` and reads `space+1`; `space` 0x80 is the SMC space (SMU7 mmSMC_IND_INDEX /
    mmSMC_IND_DATA) and 0x3280 another indirect class; the write and wait siblings share the
    shape;
  * slot-numbered device accessors: `slot-read(hwmgr, slot)` and `slot-write(hwmgr, slot, value)`
    over the PECI layer (`support/peci.c`). Their slot numbers (0x80, 0x81, 0x90, 0x94, 0x95, ...)
    are driver-internal indices into the SMU7 device register table: each resolves through the
    header table to its name and its CIK aperture offset (`fixtures/reg-names/`).

This tool finds the accessor functions from the image itself (the PECI primitives are the
functions whose assert strings name them; the slot accessors are the wrappers that forward their
own edx to PECI_ReadRegister / PECI_WriteRegister unchanged; the indirect pair and wait helpers
are the wrappers over those), then resolves every call site's space / offset / index to a
constant where the operand is a constant or a constant reaching definition within the function.
Unresolved sites are listed with the reason, never dropped. It also reports:

  * every occurrence of a named SMC-indirect (`ix`) or SMC SRAM address constant in the image,
    classified `code-immediate` or `data-word` (the byte search the static record uses);
  * every compare against a PowerPlay family bracket constant (0x14, 0x28, 0x78, 0x79), the
    family-value readers call/0058 asks for.

The image carries no slot-to-aperture table of its own: the slot numbers are the SMU7 mm
register offsets of `smu_7_0_1_d.h` and their aperture offsets are the matching CIK
`SMC_IND_INDEX_0` / `SMC_IND_DATA_0` / ... registers of `cikd.h`; the slot table is built from
those two headers, and the output header states the provenance (path and sha256) of each source.

Register names come from `fixtures/reg-names/names.tsv` and the slot-to-aperture table
`fixtures/reg-names/slots.tsv`, built from the kernel headers listed with path and sha256 in
`fixtures/reg-names/sources.tsv` (regenerate with --build-fixtures <linux drivers/gpu/drm tree>).

Output: work/maps/regs-<image sha256 prefix>.tsv (or --out PATH), columns:
  site  function  access  space  offset_or_index  name  resolved_or_reason

Usage: register-census.py --image <file> [--out PATH]
       register-census.py --build-fixtures <drivers/gpu/drm tree>
"""
import argparse
import bisect
import hashlib
import os
import re
import struct
import sys

import capstone

RIG = os.path.dirname(os.path.abspath(__file__))
FIXDIR = os.path.join(RIG, "fixtures", "reg-names")

# The headers the table is built from, paths under drivers/gpu/drm/.
SOURCES = [
    "radeon/cikd.h",
    "radeon/ppsmc.h",
    "radeon/ci_smc.c",
    "radeon/ci_dpm.c",
    "amd/include/asic_reg/smu/smu_7_0_1_d.h",
    "amd/include/asic_reg/smu/smu_7_0_1_sh_mask.h",
    "amd/include/asic_reg/gca/gfx_7_2_d.h",
    "amd/pm/powerplay/inc/smu7_ppsmc.h",
    "amd/pm/powerplay/smumgr/ci_smumgr.c",
    "radeon/smu7_discrete.h",
    "amd/pm/powerplay/inc/smu7_discrete.h",
]

PECI_STRINGS = ("PECI_ReadRegister", "PECI_WriteRegister", "PECI_WaitOnRegister",
                "PECI_WaitForRegisterUnequal")
FAMILY_BRACKETS = (0x14, 0x28, 0x78, 0x79)
MMIO_IMPORTS = {
    "VideoPortReadRegisterUlong": "mmio-read",
    "VideoPortWriteRegisterUlong": "mmio-write",
    "VideoPortReadRegisterUshort": "mmio-read",
    "VideoPortReadRegisterUchar": "mmio-read",
    "VideoPortReadRegisterBufferUchar": "mmio-read",
    "VideoPortWritePortUchar": "mmio-write",
    "VideoPortReadPortUlong": "mmio-read",
    "VideoPortWritePortUlong": "mmio-write",
}


# -- fixtures ----------------------------------------------------------------
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def build_fixtures(tree):
    """Build fixtures/reg-names from a Linux drivers/gpu/drm tree."""
    os.makedirs(FIXDIR, exist_ok=True)
    sources = []
    for rel in SOURCES:
        p = os.path.join(tree, rel)
        if not os.path.isfile(p):
            print("source absent: %s" % rel, file=sys.stderr)
            return 2
        with open(p, "rb") as f:
            lines = f.read().splitlines()
        sources.append((rel, sha256_file(p), len(lines)))
    with open(os.path.join(FIXDIR, "sources.tsv"), "w") as f:
        f.write("path\tsha256\tlines\n")
        for rel, sha, n in sources:
            f.write("drivers/gpu/drm/%s\t%s\t%d\n" % (rel, sha, n))

    names = []    # (space, value, name, source, line)
    slots = {}    # slot value -> (slot name, aperture value, aperture name, mm line, cik line)
    smu = os.path.join(tree, "amd/include/asic_reg/smu/smu_7_0_1_d.h")
    with open(smu) as f:
        for lineno, line in enumerate(f, 1):
            m = re.match(r"\s*#define\s+(ix|mm)([A-Za-z0-9_]+)\s+0x([0-9A-Fa-f]+)\s*$", line)
            if m:
                space, name, val = m.group(1), m.group(2), int(m.group(3), 16)
                names.append((space, val, name,
                              "amd/include/asic_reg/smu/smu_7_0_1_d.h", lineno))
    cik = os.path.join(tree, "radeon/cikd.h")
    cik_names = {}   # name -> (value, line)
    with open(cik) as f:
        for lineno, line in enumerate(f, 1):
            m = re.match(r"\s*#define\s+([A-Z][A-Z0-9_]+)\s+0x([0-9A-Fa-f]+)\s*$", line)
            if m:
                name, val = m.group(1), int(m.group(2), 16)
                names.append(("cik", val, name, "radeon/cikd.h", lineno))
                cik_names.setdefault(name, (val, lineno))
    # the 0x20100 firmware boundary from ci_smc.c: 0x20100 <= pc_c
    ci_smc = os.path.join(tree, "radeon/ci_smc.c")
    with open(ci_smc) as f:
        for lineno, line in enumerate(f, 1):
            if "0x20100 <= pc_c" in line:
                names.append(("sram", 0x20100, "SMC_SRAM_FIRMWARE_BOUNDARY",
                              "radeon/ci_smc.c", lineno))
                break
    # slot -> aperture pairs by shared SMU/CIK register name
    mm_by_name = {}
    for space, val, name, src, lineno in names:
        if space == "mm":
            mm_by_name.setdefault(name, (val, lineno))
    for name, (slot, mml) in mm_by_name.items():
        for cname in (name, name + "_0"):
            if cname in cik_names and cname.startswith("SMC_"):
                ap, cikl = cik_names[cname]
                prev = slots.get(slot)
                if prev is None or len(name) < len(prev[0]):
                    slots[slot] = (name, ap, cname, mml, cikl)
                break
    with open(os.path.join(FIXDIR, "slots.tsv"), "w") as f:
        f.write("slot\taperture_offset\tslot_name\taperture_name\tmm_line\tcik_line\n")
        for slot in sorted(slots):
            name, ap, cname, mml, cikl = slots[slot]
            f.write("0x%x\t0x%x\t%s\t%s\t%d\t%d\n" % (slot, ap, name, cname, mml, cikl))
    with open(os.path.join(FIXDIR, "names.tsv"), "w") as f:
        f.write("space\tvalue\tname\tsource\tline\n")
        for space, val, name, src, lineno in sorted(names, key=lambda r: (r[0], r[1], r[2])):
            f.write("%s\t0x%x\t%s\t%s\t%d\n" % (space, val, name, src, lineno))
    print("wrote fixtures/reg-names: %d names, %d slot pairs, %d sources"
          % (len(names), len(slots), len(sources)))
    return 0


class RegNames:
    def __init__(self, fixdir=FIXDIR):
        self.fixdir = fixdir
        self.names = {}     # value -> list of (space, name, source, line)
        with open(os.path.join(fixdir, "names.tsv")) as f:
            f.readline()
            for line in f:
                space, val, name, src, lineno = line.rstrip("\n").split("\t")
                self.names.setdefault(int(val, 16), []).append(
                    (space, name, src, int(lineno)))
        self.slots = {}     # slot -> (aperture, slot_name, aperture_name)
        with open(os.path.join(fixdir, "slots.tsv")) as f:
            f.readline()
            for line in f:
                p = line.rstrip("\n").split("\t")
                self.slots[int(p[0], 16)] = (int(p[1], 16), p[2], p[3])
        self.files = {}
        for fn in ("sources.tsv", "names.tsv", "slots.tsv"):
            p = os.path.join(fixdir, fn)
            self.files[fn] = (p, sha256_file(p))

    def name_of(self, value, prefer=("cik", "ix", "sram", "mm")):
        cands = self.names.get(value, [])
        if not cands:
            return None
        for sp in prefer:
            same = sorted((c for c in cands if c[0] == sp), key=lambda c: (len(c[1]), c[1]))
            if same:
                return same[0][1]
        return sorted(cands, key=lambda c: (len(c[1]), c[1]))[0][1]

    def slot_name(self, slot):
        s = self.slots.get(slot)
        if s:
            return "%s (aperture 0x%x %s)" % (s[1], s[0], s[2])
        return self.name_of(slot, prefer=("mm", "ix", "cik")) or ""


# -- PE and disassembly ------------------------------------------------------
class PE:
    def __init__(self, path):
        self.path = path
        self.img = open(path, "rb").read()
        self.sha256 = sha256_file(path)
        self.pe = struct.unpack_from("<I", self.img, 0x3C)[0]
        self.nsec = struct.unpack_from("<H", self.img, self.pe + 6)[0]
        self.opt = self.pe + 24
        self.optsz = struct.unpack_from("<H", self.img, self.pe + 20)[0]
        self.magic = struct.unpack_from("<H", self.img, self.opt)[0]
        self.base = struct.unpack_from("<Q" if self.magic == 0x20B else "<I",
                                       self.img, self.opt + 24)[0]
        self.secs = []
        for i in range(self.nsec):
            o = self.opt + self.optsz + i * 40
            name = self.img[o:o + 8].rstrip(b"\0").decode("latin-1")
            vsz, va, rsz, ro = struct.unpack_from("<IIII", self.img, o + 8)
            self.secs.append((name, va, vsz, ro, rsz))
        self.dd = self.opt + (112 if self.magic == 0x20B else 96)
        self.imports = {}
        self._parse_imports()
        self.pdata = self._parse_pdata()

    def sec_of_rva(self, rva):
        for s in self.secs:
            if s[1] <= rva < s[1] + max(s[2], s[4]):
                return s
        return None

    def rva2off(self, rva):
        s = self.sec_of_rva(rva)
        return None if s is None else s[3] + (rva - s[1])

    def off2rva(self, off):
        for name, va, vsz, ro, rsz in self.secs:
            if ro <= off < ro + rsz:
                return va + (off - ro)
        return None

    def cstr(self, rva):
        o = self.rva2off(rva)
        e = self.img.index(b"\0", o)
        return self.img[o:e].decode("ascii", "replace")

    def _parse_imports(self):
        imp_rva, _sz = struct.unpack_from("<II", self.img, self.dd + 8)
        if not imp_rva:
            return
        off = self.rva2off(imp_rva)
        while True:
            _o, _t, _f, nrva, trva = struct.unpack_from("<IIIII", self.img, off)
            if nrva == 0:
                break
            dll = self.cstr(nrva)
            toff = self.rva2off(trva)
            i = 0
            while True:
                v = struct.unpack_from("<Q", self.img, toff + i * 8)[0]
                if v == 0:
                    break
                nm = "#%d" % (v & 0xffff) if v & (1 << 63) else self.cstr(v + 2)
                self.imports[trva + i * 8] = "%s!%s" % (dll, nm)
                i += 1
            off += 20

    def _parse_pdata(self):
        rva, sz = struct.unpack_from("<II", self.img, self.dd + 3 * 8)
        pd = {}
        if not rva:
            return pd
        off = self.rva2off(rva)
        for i in range(sz // 12):
            b, e, u = struct.unpack_from("<III", self.img, off + i * 12)
            pd[b] = (e, u)
        return pd


def canon_reg(name):
    name = name.lower()
    table = {
        "al": "rax", "ah": "rax", "ax": "rax", "eax": "rax", "rax": "rax",
        "bl": "rbx", "bh": "rbx", "bx": "rbx", "ebx": "rbx", "rbx": "rbx",
        "cl": "rcx", "ch": "rcx", "cx": "rcx", "ecx": "rcx", "rcx": "rcx",
        "dl": "rdx", "dh": "rdx", "dx": "rdx", "edx": "rdx", "rdx": "rdx",
        "sil": "rsi", "si": "rsi", "esi": "rsi", "rsi": "rsi",
        "dil": "rdi", "di": "rdi", "edi": "rdi", "rdi": "rdi",
        "bpl": "rbp", "bp": "rbp", "ebp": "rbp", "rbp": "rbp",
        "spl": "rsp", "sp": "rsp", "esp": "rsp", "rsp": "rsp",
    }
    if name in table:
        return table[name]
    for i in range(8, 16):
        r = "r%d" % i
        for suf in ("", "d", "w", "b"):
            if name == r + suf:
                return r
    return name


def regs_written(ins):
    try:
        return {canon_reg(ins.reg_name(r)) for r in ins.regs_access()[1]}
    except Exception:
        return set()


VOLATILE = ("rax", "rcx", "rdx", "r8", "r9", "r10", "r11")
INCOMING = ("rcx", "rdx", "r8", "r9")


def _imm_value(imm):
    if imm < 0:
        imm &= 0xFFFFFFFFFFFFFFFF
    return imm & 0xFFFFFFFF


class ConstProp:
    """Forward constant propagation over a function's basic blocks (known-bits per register).

    Each canonical register carries (value, known_mask, reason): the bits set in known_mask are
    known to be value's bits. A 32-bit write zero-extends and makes the full value known; a
    16/8-bit write makes the low bits known and leaves the higher bits as they were; at a merge
    a bit stays known only if every path agrees on it. A call clobbers the volatile registers
    (Windows x64 ABI). Every unknown carries the reason it became unknown, which is what an
    unresolved site reports.
    """

    FULL = 0xFFFFFFFFFFFFFFFF
    TERMINATORS = ("ret", "int3")

    def __init__(self, insns, canon):
        self.insns = insns
        self.canon = canon
        self.n = len(insns)
        self.idx_of = {ins.address: i for i, ins in enumerate(insns)}
        self.states = [None] * self.n
        if not insns:
            return
        self._build_cfg()
        self._solve()

    @staticmethod
    def _wm(width):
        return (1 << (width * 8)) - 1

    def _successors(self, start, end):
        ins = self.insns[end - 1]
        mn = ins.mnemonic
        nxt = []
        ops = ins.operands or []
        if mn == "jmp":
            if ops and ops[0].type == 2 and ops[0].imm in self.idx_of:
                nxt.append(self._block_of_idx[self.idx_of[ops[0].imm]])
            return nxt
        if mn in self.TERMINATORS:
            return []
        if mn.startswith("j"):
            if ops and ops[0].type == 2 and ops[0].imm in self.idx_of:
                nxt.append(self._block_of_idx[self.idx_of[ops[0].imm]])
            if end < self.n:
                nxt.append(self._block_of_idx[end])
            return nxt
        if end < self.n:
            nxt.append(self._block_of_idx[end])
        return nxt

    def _build_cfg(self):
        leaders = {0}
        for i, ins in enumerate(self.insns):
            mn = ins.mnemonic
            ops = ins.operands or []
            if mn.startswith("j"):
                if i + 1 < self.n:
                    leaders.add(i + 1)
                if ops and ops[0].type == 2 and ops[0].imm in self.idx_of:
                    leaders.add(self.idx_of[ops[0].imm])
            elif mn == "call" or mn in self.TERMINATORS:
                if i + 1 < self.n:
                    leaders.add(i + 1)
        self.starts = sorted(leaders)
        self.block_of = [0] * self.n
        self.blocks = []
        for bi, start in enumerate(self.starts):
            end = self.starts[bi + 1] if bi + 1 < len(self.starts) else self.n
            self.blocks.append((start, end))
            for i in range(start, end):
                self.block_of[i] = bi
        self._block_of_idx = self.block_of
        self.succ = [self._successors(s, e) for s, e in self.blocks]

    def _init_state(self):
        st = {}
        for r in ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "rsp",
                  "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15"):
            st[r] = (0, 0, "incoming argument" if r in INCOMING else "entry value")
        return st

    def _merge(self, a, b, at_va):
        out = {}
        for r in a:
            av, am, ar = a[r]
            bv, bm, br = b[r]
            m = am & bm & ~(av ^ bv) & self.FULL
            if m == am == bm:
                out[r] = (av & m, m, None if m else ar)
            else:
                out[r] = (av & m, m, "varies by path (merge at 0x%x)" % at_va)
        return out

    def _read(self, st, reg, width, need_strict=True):
        """(value, reason) of the low `width` bytes of reg, if they are all known."""
        r = self.canon(reg)
        v, m, why = st.get(r, (0, 0, "no state for register"))
        wm = self._wm(width)
        if (m & wm) == wm:
            return v & wm, None
        return None, why or ("partially known (0x%x of low %d bytes)" % (m & wm, width))

    def _write(self, st, reg, value, mask, width, reason=None):
        """Set reg's low width bytes to value (mask over that width, or full)."""
        r = self.canon(reg)
        old_v, old_m, old_why = st.get(r, (0, 0, reason or "entry value"))
        wm = self._wm(width)
        if width >= 4:
            # 32-bit writes zero-extend; 64-bit writes replace all
            st[r] = (value & self.FULL, self.FULL, reason)
        else:
            keep_m = old_m & ~wm & self.FULL
            keep_v = old_v & keep_m
            new_m = keep_m | (mask & wm)
            st[r] = ((keep_v | (value & wm)) & self.FULL, new_m,
                     reason if (new_m & 0xFFFFFFFF) != 0xFFFFFFFF else None)

    def _transfer(self, ins, st):
        st = dict(st)
        mn = ins.mnemonic
        ops = ins.operands or []
        if mn == "call":
            for r in VOLATILE:
                st[r] = (0, 0, "clobbered by call at 0x%x" % ins.address)
            return st
        written = regs_written(ins)
        if not written:
            return st
        done = {}
        if mn == "xor" and len(ops) == 2 and ops[0].type == 1 and ops[1].type == 1 \
                and self.canon(ins.reg_name(ops[0].reg)) == self.canon(ins.reg_name(ops[1].reg)):
            r = self.canon(ins.reg_name(ops[0].reg))
            done[r] = (0, ops[0].size, None)
        elif mn == "mov" and len(ops) == 2 and ops[0].type == 1:
            r = self.canon(ins.reg_name(ops[0].reg))
            width = ops[0].size
            if ops[1].type == 2:
                done[r] = (ops[1].imm & self._wm(min(width, 8)), width, None)
            elif ops[1].type == 1:
                src = self.canon(ins.reg_name(ops[1].reg))
                if src == r:
                    done[r] = (st[r][0], width, st[r][2])
                else:
                    sv, sw = self._read(st, src, min(width, ops[1].size) if ops[1].size else width)
                    if sv is not None:
                        done[r] = (sv, width, None)
                    else:
                        done[r] = (None, width, sw)
            elif ops[1].type == 3:
                done[r] = (None, width, "loaded at 0x%x (%s %s)" % (
                    ins.address, mn, ins.op_str))
        elif mn == "lea" and len(ops) == 2 and ops[0].type == 1 and ops[1].type == 3:
            r = self.canon(ins.reg_name(ops[0].reg))
            width = ops[0].size
            m = ops[1].mem
            if m.base == capstone.x86.X86_REG_RIP:
                done[r] = (None, width, "rip-relative lea at 0x%x" % ins.address)
            else:
                ok = True
                base_val = 0
                why = None
                if m.base:
                    bn = self.canon(ins.reg_name(m.base))
                    if bn == r:
                        ok = False
                    else:
                        base_val, why = self._read(st, bn, 4)
                        if base_val is None:
                            ok = False
                idx_val = 0
                if m.index:
                    iname = self.canon(ins.reg_name(m.index))
                    if iname == r:
                        ok = False
                    else:
                        idx_val, why = self._read(st, iname, 4)
                        if idx_val is None:
                            ok = False
                if ok:
                    done[r] = ((base_val + idx_val * m.scale + m.disp) & self._wm(min(width, 8)),
                               width, None)
                else:
                    done[r] = (None, width, "lea %s at 0x%x%s" % (
                        ins.op_str, ins.address, (": " + why) if why else ""))
        elif mn in ("add", "sub", "or", "and", "shl", "shr", "sal", "sar") and len(ops) == 2 \
                and ops[0].type == 1:
            r = self.canon(ins.reg_name(ops[0].reg))
            width = ops[0].size
            if width <= 8:
                cur, cwhy = self._read(st, r, width)
                rhs = None
                rwhy = None
                if ops[1].type == 2:
                    rhs = ops[1].imm & self._wm(width)
                elif ops[1].type == 1:
                    rhs, rwhy = self._read(st, ins.reg_name(ops[1].reg), width)
                if cur is not None and rhs is not None and rhs < 64:
                    wm = self._wm(width)
                    if mn == "add":
                        val = (cur + rhs) & wm
                    elif mn == "sub":
                        val = (cur - rhs) & wm
                    elif mn == "or":
                        val = (cur | rhs) & wm
                    elif mn == "and":
                        val = (cur & rhs) & wm
                    elif mn in ("shl", "sal"):
                        val = (cur << rhs) & wm
                    elif mn == "shr":
                        val = (cur >> rhs) & wm
                    else:
                        val = (cur >> rhs) & wm
                    done[r] = (val, width, None)
                else:
                    done[r] = (None, width, cwhy or rwhy
                               or "%s %s at 0x%x" % (mn, ins.op_str, ins.address))
        for r in written:
            if r in done and done[r][0] is not None:
                val, width, why = done[r]
                self._write(st, r, val, self._wm(min(width, 8)), width, why)
            elif r in done:
                _v, width, why = done[r]
                st[r] = (0, 0, why or "%s %s at 0x%x" % (mn, ins.op_str, ins.address))
            else:
                st[r] = (0, 0, "%s %s at 0x%x" % (mn, ins.op_str, ins.address))
        return st

    def _solve(self):
        in_states = [None] * len(self.blocks)
        in_states[0] = self._init_state()
        work = [0]
        iters = 0
        while work and iters < 500:
            iters += 1
            bi = work.pop(0)
            st = in_states[bi]
            if st is None:
                continue
            s, e = self.blocks[bi]
            for i in range(s, e):
                st = self._transfer(self.insns[i], st)
            for t in self.succ[bi]:
                if in_states[t] is None:
                    in_states[t] = st
                    work.append(t)
                else:
                    merged = self._merge(in_states[t], st, self.insns[self.blocks[t][0]].address)
                    if merged != in_states[t]:
                        in_states[t] = merged
                        work.append(t)
        for bi, (s, e) in enumerate(self.blocks):
            st = in_states[bi]
            if st is None:
                st = self._init_state()
            for i in range(s, e):
                self.states[i] = st
                st = self._transfer(self.insns[i], st)

    def value_before(self, idx, reg, width=4):
        r = self.canon(reg)
        if idx < 0 or idx >= self.n or self.states[idx] is None:
            return None, "no state at instruction"
        v, m, why = self.states[idx].get(r, (0, 0, "no state for register"))
        wm = self._wm(width)
        if (m & wm) == wm:
            return v & wm, None
        if why is None:
            why = "partially known (0x%x of low %d bytes)" % (m & wm, width)
        return None, why


class Census:
    def __init__(self, path, names):
        self.pe = PE(path)
        self.names = names
        self.md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self.md.detail = True
        self.base = self.pe.base
        self.starts = sorted(self.pe.pdata)
        self.insns = {}
        for b in self.starts:
            e = self.pe.pdata[b][0]
            off = self.pe.rva2off(b)
            endoff = self.pe.rva2off(e)
            if off is None or endoff is None:
                self.insns[b] = []
                continue
            try:
                self.insns[b] = list(self.md.disasm(self.pe.img[off:endoff], self.base + b))
            except Exception:
                self.insns[b] = []
        self.accessors = {}   # fn rva -> kind
        self.comments = []
        self._discover()

    def fn_of(self, rva):
        i = bisect.bisect_right(self.starts, rva) - 1
        if i >= 0 and rva < self.pe.pdata[self.starts[i]][0]:
            return self.starts[i]
        return None

    def name(self, rva):
        return "FUN_%08x" % (self.base + rva)

    def _calls(self, insns):
        out = []
        for i, ins in enumerate(insns):
            if ins.mnemonic in ("call", "jmp") and ins.operands:
                op = ins.operands[0]
                if op.type == 2:
                    out.append((i, op.imm - self.base))
                elif op.type == 3 and op.mem.base == capstone.x86.X86_REG_RIP:
                    trva = ins.address + ins.size + op.mem.disp - self.base
                    if trva in self.pe.imports:
                        out.append((i, ("import", self.pe.imports[trva])))
        return out

    def _discover(self):
        pe = self.pe
        # PECI primitives: the functions whose assert strings name them
        str_rva = {}
        for s in PECI_STRINGS:
            off = pe.img.find(s.encode() + b"\0")
            if off >= 0:
                str_rva[pe.off2rva(off)] = s
        fn_by_string = {}
        for b in self.starts:
            for ins in self.insns[b]:
                for op in (ins.operands or []):
                    if op.type == 3 and op.mem.base == capstone.x86.X86_REG_RIP:
                        t = ins.address + ins.size + op.mem.disp - self.base
                        if t in str_rva:
                            fn_by_string[str_rva[t]] = b
        peci = {}
        for s, fn in fn_by_string.items():
            if s == "PECI_ReadRegister":
                peci["read"] = fn
            elif s == "PECI_WriteRegister":
                peci["write"] = fn
            elif s == "PECI_WaitOnRegister":
                peci["wait"] = fn
            elif s == "PECI_WaitForRegisterUnequal":
                peci["wait_unequal"] = fn
        self.comments.append("# PECI primitives: " + ", ".join(
            "%s=FUN_%08x" % (k, self.base + v) for k, v in sorted(peci.items())))

        def edx_untouched_block(insns, call_idx):
            for j in range(call_idx - 1, max(-1, call_idx - 14), -1):
                ins = insns[j]
                mn = ins.mnemonic
                if mn in ("call", "ret", "int3") or mn.startswith("j"):
                    break
                if "rdx" in regs_written(ins):
                    return False
            return True

        def block_loads_device(insns, call_idx):
            # the slot accessors unwrap the hwmgr pointer: mov rcx, [reg + 0x40] in the call block
            for j in range(call_idx - 1, max(-1, call_idx - 14), -1):
                ins = insns[j]
                mn = ins.mnemonic
                if mn in ("call", "ret", "int3") or mn.startswith("j"):
                    break
                ops = ins.operands or []
                if mn == "mov" and len(ops) == 2 and ops[0].type == 1 \
                        and canon_reg(ins.reg_name(ops[0].reg)) == "rcx" \
                        and ops[1].type == 3 and ops[1].mem.base != capstone.x86.X86_REG_RIP \
                        and ops[1].mem.disp == 0x40:
                    return True
            return False

        # slot accessors: wrappers whose call block forwards their own edx to PECI read/write/wait
        # and unwraps the device pointer from its hwmgr argument
        found = {"read": [], "write": [], "wait": [], "wait_unequal": []}
        for b in self.starts:
            for idx, tgt in self._calls(self.insns[b]):
                if not isinstance(tgt, int):
                    continue
                for role, pfn in peci.items():
                    if tgt == pfn and edx_untouched_block(self.insns[b], idx) \
                            and block_loads_device(self.insns[b], idx):
                        found.setdefault(role, []).append(b)
        roles = {"slot-read": found.get("read", []),
                 "slot-write": found.get("write", []),
                 "wait-on-register": found.get("wait", []),
                 "wait-unequal": found.get("wait_unequal", [])}
        for kind, cands in roles.items():
            for b in sorted(set(cands)):
                self.accessors[b] = kind

        # generic helpers (assert/report): direct call targets used by > 100 functions
        target_callers = {}
        for b in self.starts:
            for tgt in self._direct_targets(self.insns[b]):
                target_callers[tgt] = target_callers.get(tgt, 0) + 1
        generic = {t for t, n in target_callers.items() if n > 100}

        # wrappers over the slot accessors: small functions whose calls and tail jmp go only to
        # accessor functions (or generic assert helpers), classified by the accessor sequence
        for b in self.starts:
            if b in self.accessors:
                continue
            if self.pe.pdata[b][0] - b > 0x100:
                continue
            kinds = []
            ok = True
            first_acc_idx = None
            for i, ins in enumerate(self.insns[b]):
                tgts = []
                if ins.mnemonic in ("call", "jmp") and ins.operands \
                        and ins.operands[0].type == 2:
                    tgts.append(ins.operands[0].imm - self.base)
                for tgt in tgts:
                    if tgt in self.accessors:
                        kinds.append(self.accessors[tgt])
                        if first_acc_idx is None:
                            first_acc_idx = i
                    elif tgt in generic:
                        continue
                    else:
                        ok = False
                if not ok:
                    break
            if not ok or not kinds:
                continue
            # a pass-through wrapper forwards its own rcx (hwmgr) and rdx (slot/space) unchanged
            forwarded = True
            for ins in self.insns[b][:first_acc_idx]:
                wr = regs_written(ins)
                if "rcx" in wr or "rdx" in wr:
                    forwarded = False
                    break
            if not forwarded:
                continue
            if kinds == ["slot-write", "slot-read"]:
                self.accessors[b] = "read-indirect"
            elif kinds == ["slot-write", "slot-write"]:
                self.accessors[b] = "write-indirect"
            elif kinds == ["slot-write", "wait-on-register"]:
                self.accessors[b] = "write-then-wait"
            elif kinds == ["slot-write", "wait-unequal"]:
                self.accessors[b] = "write-then-wait-unequal"
            elif kinds == ["slot-read", "slot-write"]:
                self.accessors[b] = "read-modify-write"
            elif kinds == ["slot-read", "slot-read"]:
                self.accessors[b] = "slot-read-pair"
        # one more pass so a wrapper over an indirect accessor is seen (not needed today)
        for fn, kind in sorted(self.accessors.items()):
            self.comments.append("# accessor %s %s" % (self.name(fn), kind))

    def _direct_targets(self, insns):
        """Direct call and jmp targets of a function (in order)."""
        out = []
        for ins in insns:
            if ins.mnemonic in ("call", "jmp") and ins.operands \
                    and ins.operands[0].type == 2:
                out.append(ins.operands[0].imm - self.base)
        return out

    def _constprop(self, insns):
        if not hasattr(self, "_cp_cache"):
            self._cp_cache = {}
        key = id(insns)
        if key not in self._cp_cache:
            self._cp_cache[key] = ConstProp(insns, canon_reg)
        return self._cp_cache[key]

    def _arg(self, insns, idx, reg, width=4):
        cp = self._constprop(insns)
        return cp.value_before(idx, reg, width)

    def _offset_from(self, insns, idx, reg, depth=0):
        """The constant displacement off an (unknown) base register: lea [base+disp]."""
        reg = canon_reg(reg)
        if depth > 8:
            return None, "register chain too deep"
        for j in range(idx - 1, -1, -1):
            ins = insns[j]
            ops = ins.operands or []
            if reg not in regs_written(ins):
                continue
            if ins.mnemonic == "lea" and len(ops) == 2 and ops[0].type == 1 \
                    and canon_reg(ins.reg_name(ops[0].reg)) == reg and ops[1].type == 3:
                m = ops[1].mem
                if m.index != 0:
                    return None, "lea %s at 0x%x (dynamic index)" % (ins.op_str, ins.address)
                return m.disp & 0xFFFFFFFF, None
            if ins.mnemonic == "mov" and len(ops) == 2 and ops[0].type == 1 \
                    and canon_reg(ins.reg_name(ops[0].reg)) == reg and ops[1].type == 1:
                src = canon_reg(ins.reg_name(ops[1].reg))
                if src != reg:
                    return self._offset_from(insns, j, src, depth + 1)
            return None, "%s %s at 0x%x" % (ins.mnemonic, ins.op_str, ins.address)
        return None, "no write to %s before the call" % reg

    def census(self):
        rows = []
        pe = self.pe
        # 1. accessor call sites
        for b in self.starts:
            insns = self.insns[b]
            for idx, tgt in self._calls(insns):
                if not isinstance(tgt, int) or tgt not in self.accessors:
                    continue
                kind = self.accessors[tgt]
                site = "0x%x" % (insns[idx].address)
                if kind == "slot-read":
                    val, why = self._arg(insns, idx, "rdx")
                    rows.append(self._row(site, b, kind, "slot", val, why,
                                          slot=True))
                elif kind == "slot-write":
                    val, why = self._arg(insns, idx, "rdx")
                    rows.append(self._row(site, b, kind, "slot", val, why, slot=True))
                elif kind in ("read-indirect", "write-indirect"):
                    sp, spwhy = self._arg(insns, idx, "rdx")
                    val, why = self._arg(insns, idx, "r8")
                    space = self._space(sp, spwhy)
                    rows.append(self._row(site, b, kind, space, val, why,
                                          space_why=None if sp is not None else spwhy))
                elif kind in ("wait-on-register", "wait-unequal"):
                    val, why = self._arg(insns, idx, "rdx")
                    rows.append(self._row(site, b, kind, "slot", val, why, slot=True))
                elif kind in ("write-then-wait", "write-then-wait-unequal", "read-modify-write"):
                    sp, spwhy = self._arg(insns, idx, "rdx")
                    val, why = self._arg(insns, idx, "r8")
                    space = self._space(sp, spwhy)
                    rows.append(self._row(site, b, kind, space, val, why,
                                          space_why=None if sp is not None else spwhy))
        # 2. direct MMIO call sites through VideoPort register/port accessors
        for b in self.starts:
            insns = self.insns[b]
            for idx, tgt in self._calls(insns):
                if not isinstance(tgt, tuple):
                    continue
                api = tgt[1].split("!", 1)[1]
                if api not in MMIO_IMPORTS:
                    continue
                kind = MMIO_IMPORTS[api]
                site = "0x%x" % insns[idx].address
                val, why = self._offset_from(insns, idx, "rcx")
                name = self.names.name_of(val) if val is not None else None
                rows.append((site, self.name(b), kind, "mmio",
                             ("0x%x" % val) if val is not None else "-",
                             name or "",
                             "resolved" if val is not None else "unresolved: %s" % why))
        # 3. byte-search occurrences of named SMC-indirect / SRAM address constants
        value_names = {}
        for val, cands in self.names.names.items():
            for sp, nm, src, ln in cands:
                if sp in ("ix", "sram"):
                    prev = value_names.get(val)
                    if prev is None or (sp == "sram" and prev[0] != "sram"):
                        value_names[val] = (sp, self.names.name_of(val, prefer=(sp,)))
                    break
        # instruction span map for classifying code immediates
        spans = []   # sorted by start va: (start, end, fn, [imm values])
        for b in self.starts:
            for ins in self.insns[b]:
                imms = [op.imm for op in (ins.operands or []) if op.type == 2]
                if imms:
                    spans.append((ins.address, ins.address + ins.size, b, imms))
        spans.sort()
        span_starts = [s[0] for s in spans]
        img = pe.img
        seen = {}
        for i in range(len(img) - 3):
            v = int.from_bytes(img[i:i + 4], "little")
            if v not in value_names:
                continue
            sp, nm = value_names[v]
            rva = pe.off2rva(i)
            if rva is None:
                continue
            va = self.base + rva
            j = bisect.bisect_right(span_starts, va) - 1
            code = None
            if j >= 0:
                s, e, fn, imms = spans[j]
                if s < va < e and v in imms:
                    code = fn
            if code is not None:
                rows.append(("0x%x" % va, self.name(code), "code-immediate", sp,
                             "0x%x" % v, nm, "resolved"))
            else:
                sec = pe.sec_of_rva(rva)
                rows.append(("0x%x" % va, "-", "data-word", sp,
                             "0x%x" % v, nm,
                             "resolved (%s)" % (sec[0] if sec else "?")))
        # 4. family-value comparisons
        for b in self.starts:
            for ins in self.insns[b]:
                if not ins.mnemonic.startswith("cmp"):
                    continue
                for op in (ins.operands or []):
                    if op.type == 2 and op.imm in FAMILY_BRACKETS:
                        rows.append(("0x%x" % ins.address, self.name(b), "family-compare",
                                     "family", "0x%x" % op.imm, "",
                                     "resolved: %s %s" % (ins.mnemonic, ins.op_str)))
                        break
        rows.sort(key=lambda r: (int(r[0], 16), r[2]))
        return rows

    def _space(self, sp, why):
        if sp == 0x80:
            return "SMC"
        if sp == 0x3280:
            return "other"
        if sp is None:
            return "unresolved"
        return "0x%x" % sp

    def _row(self, site, b, kind, space, val, why, slot=False, space_why=None):
        if val is None:
            reason = "unresolved: %s" % why
            if space_why:
                reason += "; space: %s" % space_why
            return (site, self.name(b), kind, space, "-", "", reason)
        name = self.names.slot_name(val) if slot else (self.names.name_of(val) or "")
        if space_why:
            return (site, self.name(b), kind, space, "0x%x" % val, name,
                    "index resolved; unresolved space: %s" % space_why)
        return (site, self.name(b), kind, space, "0x%x" % val, name, "resolved")


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--image", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--build-fixtures", default=None)
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    if a.build_fixtures:
        return build_fixtures(a.build_fixtures)
    if not a.image or not os.path.isfile(a.image):
        print("input error: --image <file> is required", file=sys.stderr)
        return 2
    names = RegNames()
    c = Census(a.image, names)
    rows = c.census()
    out = a.out or os.path.join(RIG, "work", "maps",
                                "regs-%s.tsv" % c.pe.sha256[:8])
    lines = []
    lines.append("# register-census image %s sha256 %s base 0x%x" % (
        os.path.basename(a.image), c.pe.sha256, c.pe.base))
    for fn, (p, sha) in sorted(names.files.items()):
        lines.append("# table fixtures/reg-names/%s sha256 %s" % (fn, sha))
    for slot in sorted(names.slots):
        ap_off, sname, aname = names.slots[slot]
        lines.append("# slot-table 0x%x -> aperture 0x%x %s (%s)" % (
            slot, ap_off, aname, sname))
    lines.extend(c.comments)
    lines.append("site\tfunction\taccess\tspace\toffset_or_index\tname\tresolved_or_reason")
    for r in rows:
        lines.append("\t".join(r))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, out)
    print("wrote %s (%d rows)" % (out, len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
