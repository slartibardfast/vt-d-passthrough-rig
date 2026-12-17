#!/usr/bin/env python3
"""display-cross-build.py - match XPDM display-path routines across builds.

For plan/0013#the-display-path-cross-build-match (call/0060). The display driver
`ati2dvag.dll` and the miniport `ati2mtag.sys` were built twice for Windows XP (x64 and x86).
This tool locates the named XPDM routines in the x64 and x32 images, compares the control-flow
shape of each matched pair, and writes one table row per routine.

How routines are located
  - Display DLL entry points come from the image's own DRVFN table (the display driver exports
    only DrvEnableDriver conceptually; these ATI builds carry no export directory, so the table
    is found in the data sections as the unique array of (INDEX_Drv*, function) pairs whose
    function pointers fall in executable sections). The index numbers are winddi.h's
    INDEX_DrvEnablePDEV=0, INDEX_DrvEnableSurface=3, INDEX_DrvAssertMode=5.
  - DrvEnableSurface and DrvAssertMode are small dispatchers in both builds: they test a feature
    bit in the PDEV/device extension and route to two implementations, one for the feature path
    and one for the base path. The tool resolves both targets and compares the feature-path
    implementations (the base-path pairs are compared too and noted in comments).
  - Miniport handlers come from the miniport's HwStartIO IOCTL dispatch. The x64 dispatch is a
    range check and jump table, the x32 dispatch a comparison tree; the handler addresses were
    read from that dispatch and are pinned here together with the image sha256s.

How a pair is compared
  Each function is split into basic blocks at calls, branches and returns, and each block is
  reduced to a semantic token sequence: calls (imported calls keep their import name, internal
  calls are CALL:internal), conditional branches (JCC), jumps (JMP), returns (RET), tail calls
  (TAILCALL) and IOCTL code immediates (IOCTL:0x...). Stack-frame moves, register saves,
  arithmetic, moves and comparisons are dropped because they differ between the x86 and x64
  compilers without changing the routine's control and API contract. Pure jump trampoline blocks
  are collapsed. The two block sequences are aligned with difflib; matched blocks are coverage,
  and the first non-equal opcode names the first divergent basic block (with both addresses and
  normalized tokens) or the row states "no divergence found".
"""
import argparse
import difflib
import hashlib
import struct
import sys
from pathlib import Path

import capstone

RIG = Path(__file__).resolve().parent

DEFAULT_X64_DISPLAY = RIG / "work" / "package" / "ati2dvag.dll"
DEFAULT_X32_DISPLAY = RIG / "work" / "x86-twin" / "ati2dvag.dll"
DEFAULT_X64_MINIPORT = RIG / "work" / "rea" / "stageE-ati2mtag.sys"
DEFAULT_X32_MINIPORT = RIG / "work" / "rea" / "pack3-x86-ati2mtag.sys"
DEFAULT_WIN7_X64 = RIG / "work" / "rea" / "win7-x64-atikmdag.sys"
DEFAULT_WIN7_X86 = RIG / "work" / "rea" / "win7-x86-atikmdag.sys"

SHA256 = {
    "x64_display": "90cfb9af70613773ccb1fe9500681255e416e45abd431958ab63174767349b73",
    "x32_display": "c7eaa089f8e39f601cbd4387443799d6e24a7bfc19bac5c11377b3571c50c6eb",
    "x64_miniport": "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5",
    "x32_miniport": "22a46f3ae4897b140158119d0dc10f8bd23d6034921e48d41b6a8fd207bdef85",
    "win7_x64": "119c85492edca82731e23a261de39a72783713b01b89d8fa2f47400eb03c7c57",
    "win7_x86": "afdff78d61d1495bd51197cf26eb34f77871da0a13e9056de3776c9364fbc9a9",
}

INDEX_NAMES = dict([
    (0, "DrvEnablePDEV"), (1, "DrvCompletePDEV"), (2, "DrvDisablePDEV"),
    (3, "DrvEnableSurface"), (4, "DrvDisableSurface"), (5, "DrvAssertMode"),
    (41, "DrvGetModes"),
])

MODE_IOCTLS = {
    0x230400: "IOCTL_VIDEO_QUERY_AVAIL_MODES",
    0x230404: "IOCTL_VIDEO_QUERY_NUM_AVAIL_MODES",
    0x230408: "IOCTL_VIDEO_QUERY_CURRENT_MODE",
    0x23040C: "IOCTL_VIDEO_SET_CURRENT_MODE",
    0x230458: "IOCTL_VIDEO_MAP_VIDEO_MEMORY",
    0x23045C: "IOCTL_VIDEO_UNMAP_VIDEO_MEMORY",
    0x230474: "IOCTL_VIDEO_SHARE_VIDEO_MEMORY",
    0x230478: "IOCTL_VIDEO_UNSHARE_VIDEO_MEMORY",
}

DISPLAY_PATH_IOCTLS = (0x232000, 0x232204, 0x232260, 0x232358)

# HwStartIO mode IOCTL handlers (decoded from the x64 jump table at HwStartIO+0x8a and the x32
# comparison tree at HwStartIO+0x52) and the handlers for the private IOCTLs the display driver
# issues on the PDEV/Surface/AssertMode path, pinned by the image sha256s above.
MINIPORT_MODES = {
    "x64": {
        0x230400: 0x7C0240, 0x230404: 0x7C02F0, 0x230408: 0x7C0170,
        0x23040C: 0x7C03A0, 0x230458: 0x7BF590, 0x230474: 0x7BF790,
        0x232000: 0x7C0B10, 0x232204: 0x7C2120, 0x232260: 0x7C4D00,
        0x232358: 0x7BE120,
    },
    "x32": {
        0x230400: 0x5995C6, 0x230404: 0x59963E, 0x230408: 0x59954A,
        0x23040C: 0x5996BE, 0x230458: 0x598D9C, 0x230474: 0x599C08,
        0x232000: 0x599CD8, 0x232204: 0x59A91E, 0x232260: 0x59D744,
        0x232358: 0x5980F8,
    },
}


class PEImage:
    def __init__(self, path):
        self.path = Path(path)
        self.raw = self.path.read_bytes()
        b = self.raw
        e = struct.unpack_from("<I", b, 0x3C)[0]
        if b[e:e + 4] != b"PE\0\0":
            raise SystemExit("%s is not a PE image" % path)
        self.e_lfanew = e
        opt = e + 24
        optsz = struct.unpack_from("<H", b, e + 20)[0]
        nsec = struct.unpack_from("<H", b, e + 6)[0]
        self.magic = struct.unpack_from("<H", b, opt)[0]
        self.is64 = self.magic == 0x20B
        self.base = struct.unpack_from("<Q" if self.is64 else "<I",
                                       b, opt + (24 if self.is64 else 28))[0]
        dd = opt + (112 if self.is64 else 96)
        self.sections = []
        for i in range(nsec):
            o = opt + optsz + i * 40
            name = b[o:o + 8].rstrip(b"\0").decode("latin1")
            vsz, va, rsz, ro = struct.unpack_from("<IIII", b, o + 8)
            ch = struct.unpack_from("<I", b, o + 36)[0]
            self.sections.append({
                "name": name, "va": self.base + va, "vsz": vsz, "rsz": rsz,
                "ro": ro, "chars": ch,
            })
        self.md = capstone.Cs(capstone.CS_ARCH_X86,
                              capstone.CS_MODE_64 if self.is64 else capstone.CS_MODE_32)
        self.md.detail = True
        self.imports = self._imports(dd)
        self.pdata = self._pdata(dd)
        # Adjacent .pdata records are chained chunks of one function (shrink-wrapped prolog or
        # epilog splits); only a record that does not touch its predecessor starts a function.
        self.pdata_starts = set()
        prev_end = None
        for b, e in self.pdata:
            if prev_end is None or b != prev_end:
                self.pdata_starts.add(b)
            prev_end = e

    def _va2off(self, va):
        for s in self.sections:
            if s["va"] <= va < s["va"] + max(s["vsz"], s["rsz"]):
                d = va - s["va"]
                if d < s["rsz"]:
                    return s["ro"] + d
        return None

    def _section_at(self, va):
        for s in self.sections:
            if s["va"] <= va < s["va"] + max(s["vsz"], s["rsz"]):
                return s
        return None

    def is_executable(self, va):
        s = self._section_at(va)
        return bool(s and (s["chars"] & 0x20000000))

    def _imports(self, dd):
        b = self.raw
        irva, _isz = struct.unpack_from("<II", b, dd + 8)
        o = self._va2off(self.base + irva) if irva else None
        out = {}
        if o is None:
            return out
        i = 0
        while True:
            ilt, _ts, _fc, nm, iat = struct.unpack_from("<IIIII", b, o + i * 20)
            if not nm and not ilt and not iat:
                break
            no = self._va2off(self.base + nm)
            end = b.index(b"\0", no)
            dll = b[no:end].decode("latin1")
            t = ilt or iat
            to = self._va2off(self.base + t)
            j = 0
            while True:
                v = struct.unpack_from("<Q" if self.is64 else "<I", b, to)[0]
                if not v:
                    break
                if v & (1 << (63 if self.is64 else 31)):
                    name = "#%d" % (v & 0xFFFF)
                else:
                    no2 = self._va2off(self.base + v)
                    end2 = b.index(b"\0", no2 + 2)
                    name = b[no2 + 2:end2].decode("latin1")
                out[self.base + iat + j * (8 if self.is64 else 4)] = dll + "!" + name
                to += 8 if self.is64 else 4
                j += 1
            i += 1
        return out

    def _pdata(self, dd):
        b = self.raw
        rva, sz = struct.unpack_from("<II", b, dd + 3 * 8)
        o = self._va2off(self.base + rva) if rva else None
        if o is None:
            return []
        out = []
        for i in range(sz // 12):
            bb, ee, _uu = struct.unpack_from("<III", b, o + i * 12)
            out.append((self.base + bb, self.base + ee))
        out.sort()
        return out

    def insns_at(self, va):
        o = self._va2off(va)
        if o is None:
            return []
        return list(self.md.disasm(self.raw[o:o + 16], va))

    def instruction(self, va):
        insns = self.insns_at(va)
        return insns[0] if insns else None

    def looks_like_function_start(self, va):
        if self.pdata:
            return va in self.pdata_starts
        o = self._va2off(va)
        if o is None or o < 4:
            return False
        return self.raw[o - 4:o] == b"\xcc\xcc\xcc\xcc"

    def direct_imm_target(self, ins):
        if ins and ins.operands and ins.operands[0].type == capstone.x86.X86_OP_IMM:
            m = ins.mnemonic
            if m in ("call", "callq", "jmp") or (m.startswith("j") and m != "jmp"):
                return ins.operands[0].imm
        return None

    def indirect_import(self, ins):
        if not ins.operands or ins.operands[0].type != capstone.x86.X86_OP_MEM:
            return None
        op = ins.operands[0]
        if self.is64 and op.mem.base == capstone.x86.X86_REG_RIP:
            return self.imports.get(ins.address + ins.size + op.mem.disp)
        if not self.is64:
            return self.imports.get(op.mem.disp)
        return None


def find_drvfn_table(pe):
    """Find the DRVFN array in this display DLL; return {index: function VA} and table address."""
    stride = 16 if pe.is64 else 8
    best = None
    for s in pe.sections:
        if s["chars"] & 0x20000000:
            continue
        data = pe.raw[s["ro"]:s["ro"] + s["rsz"]]
        for off in range(0, len(data) - stride * 8, 4):
            entries = {}
            p = off
            count = 0
            while p + stride <= len(data) and count < 128:
                if pe.is64:
                    idx, pad, pfn = struct.unpack_from("<IIQ", data, p)
                    if pad != 0:
                        break
                else:
                    idx, pfn = struct.unpack_from("<II", data, p)
                if idx > 93 or idx in entries or not pe.is_executable(pfn):
                    break
                entries[idx] = pfn
                count += 1
                p += stride
            if count >= 10 and 0 in entries and 3 in entries and 5 in entries:
                if best is None or count > len(best[1]):
                    table_va = s["va"] + off
                    best = (table_va, entries)
    if best is None:
        raise SystemExit("%s: no DRVFN table found" % pe.path)
    return best


def resolve_display_wrapper(pe, entry):
    """If entry is a tiny feature-bit dispatcher, return (taken_target, else_target); else None."""
    first = pe.instruction(entry)
    if first is None:
        return None
    # A wrapper starts with a bit/byte feature test and a conditional branch in its first block.
    o = pe._va2off(entry)
    md = pe.md
    insns = []
    cur = entry
    jcc = None
    for _ in range(12):
        ins = pe.instruction(cur)
        if ins is None:
            break
        insns.append(ins)
        if ins.mnemonic == "call" or ins.mnemonic == "callq":
            break
        if ins.mnemonic.startswith("j") and ins.mnemonic != "jmp":
            jcc = ins
            break
        if ins.mnemonic in ("jmp", "ret", "retn", "int3"):
            break
        cur = ins.address + ins.size
    if jcc is None:
        return None
    # No IOCTL immediate in the wrapper itself.
    for ins in insns:
        for op in ins.operands:
            if op.type == capstone.x86.X86_OP_IMM and 0x230000 <= op.imm <= 0x233FFF:
                return None
    op0 = jcc.operands[0] if jcc.operands else None
    if op0 is None or op0.type != capstone.x86.X86_OP_IMM:
        return None
    target = op0.imm
    fallthrough = jcc.address + jcc.size

    def transfer_at(start):
        cur = start
        for _ in range(12):
            ins = pe.instruction(cur)
            if ins is None:
                return None
            if ins.mnemonic in ("call", "callq", "jmp"):
                tgt = pe.direct_imm_target(ins)
                if tgt is not None and pe.is_executable(tgt):
                    # a branch to a helper inside the same tiny wrapper is not the target;
                    # the implementations are outside the wrapper's first few blocks
                    if not (entry <= tgt < entry + 0x40):
                        return tgt
                return None
            if ins.mnemonic.startswith("j") or ins.mnemonic in ("ret", "retn", "int3"):
                return None
            cur = ins.address + ins.size
        return None

    taken = transfer_at(fallthrough)
    else_t = transfer_at(target)
    if taken is None or else_t is None or taken == else_t:
        return None
    return taken, else_t


def blocks_of(pe, entry):
    """CFG over one function: blocks split at call, branch and ret; tail jumps not followed."""
    blocks = {}
    queue = [entry]
    seen = set()
    while queue and len(blocks) < 4000:
        start = queue.pop(0)
        if start in seen:
            continue
        if start != entry and pe.looks_like_function_start(start):
            continue
        seen.add(start)
        insns = []
        succ = []
        cur = start
        while True:
            ins = pe.instruction(cur)
            if ins is None:
                break
            if ins.mnemonic == "int3":
                break
            insns.append(ins)
            m = ins.mnemonic
            if m in ("call", "callq"):
                nxt = ins.address + ins.size
                succ = [nxt]
                if nxt not in seen:
                    queue.append(nxt)
                break
            if m == "jmp":
                tgt = pe.direct_imm_target(ins)
                if tgt is None:
                    succ = ["indirect"]
                elif pe.looks_like_function_start(tgt):
                    succ = ["tailcall"]
                else:
                    succ = [tgt]
                    if tgt not in seen:
                        queue.append(tgt)
                break
            if m.startswith("j") and m != "jmp":
                tgt = pe.direct_imm_target(ins)
                nxt = ins.address + ins.size
                succ = [nxt]
                if tgt is not None:
                    succ.append(tgt)
                for s0 in succ:
                    if s0 not in seen:
                        queue.append(s0)
                break
            if m in ("ret", "retn", "retf", "iret", "iretd", "iretq"):
                succ = []
                break
            cur = ins.address + ins.size
            if len(insns) > 400:
                break
        blocks[start] = (insns, succ)
    order = []
    vis = set()

    def dfs(a):
        if a in vis or a not in blocks:
            return
        vis.add(a)
        order.append(a)
        for s in blocks[a][1]:
            if isinstance(s, int):
                dfs(s)

    dfs(entry)
    for a in sorted(blocks):
        if a not in vis:
            order.append(a)
    return blocks, order


def normalized_tokens(pe, insns):
    toks = []
    for ins in insns:
        m = ins.mnemonic
        op = ins.op_str
        if m in ("push", "pop", "leave", "enter", "nop", "int3"):
            continue
        if m in ("mov", "movzx", "movsx", "movsxd", "lea", "xor", "and", "add", "sub") and (
                "rsp" in op or "esp" in op or "rbp" in op or "ebp" in op):
            continue
        ioctl = None
        for o in ins.operands:
            if o.type == capstone.x86.X86_OP_IMM and 0x230000 <= o.imm <= 0x233FFF:
                ioctl = o.imm
        if ioctl is not None:
            toks.append("IOCTL:0x%x" % ioctl)
        if m in ("call", "callq"):
            imp = pe.indirect_import(ins)
            if imp is not None:
                toks.append("CALL:" + imp.split("!")[-1])
            elif pe.direct_imm_target(ins) is not None:
                toks.append("CALL:internal")
            else:
                toks.append("CALL:indirect")
        elif m == "jmp":
            tgt = pe.direct_imm_target(ins)
            if tgt is not None and pe.looks_like_function_start(tgt):
                toks.append("TAILCALL")
            else:
                toks.append("JMP")
        elif m.startswith("j") and m != "jmp":
            toks.append("JCC")
        elif m in ("ret", "retn", "retf", "iret", "iretd", "iretq"):
            toks.append("RET")
    return tuple(toks)


def function_sequence(pe, entry):
    blocks, order = blocks_of(pe, entry)
    tokens = {a: normalized_tokens(pe, blocks[a][0]) for a in blocks}

    def is_trampoline(a):
        insns = blocks[a][0]
        return (len(insns) == 1 and insns[0].mnemonic == "jmp" and
                tokens[a] == ("JMP",) and blocks[a][1] and
                isinstance(blocks[a][1][0], int))

    def resolve(a):
        seen = set()
        while a in tokens and is_trampoline(a) and a not in seen:
            seen.add(a)
            a = blocks[a][1][0]
        return a

    # A compiler often emits one shared pop/ret epilogue block and has each return branch
    # jmp to it; the other compiler inlines the epilogue in every branch. Absorb the shared
    # ret-only block into its jmp predecessors so both shapes compare as RET.
    incoming = {a: [] for a in blocks}
    for a in blocks:
        for idx, s0 in enumerate(blocks[a][1]):
            if isinstance(s0, int) and s0 in incoming:
                incoming[s0].append((a, idx))
    absorbed = set()
    changed = True
    while changed:
        changed = False
        for a in list(blocks):
            if a == entry or a in absorbed or tokens[a] != ("RET",):
                continue
            inc = [(pred, idx) for pred, idx in incoming.get(a, [])
                   if pred not in absorbed]
            if not inc:
                continue
            ok = True
            for pred, _idx in inc:
                pt = tokens.get(pred, ())
                if not (pt and pt[-1] == "JMP" and len(blocks[pred][1]) == 1 and
                        blocks[pred][1][0] == a):
                    ok = False
                    break
            if ok:
                absorbed.add(a)
                for pred, _idx in inc:
                    tokens[pred] = tokens[pred][:-1] + ("RET",)
                changed = True
                break

    seq = []
    vis = set()

    def walk(a):
        a = resolve(a)
        if a in vis or a not in blocks or a in absorbed:
            return
        vis.add(a)
        if tokens[a]:
            seq.append((a, tokens[a]))
        for s in blocks[a][1]:
            if isinstance(s, int):
                walk(s)

    walk(entry)
    return seq


def direct_ioctls(pe, entry):
    blocks, order = blocks_of(pe, entry)
    found = set()
    callees = set()
    for a in order:
        for ins in blocks[a][0]:
            for o in ins.operands:
                if o.type == capstone.x86.X86_OP_IMM and 0x230000 <= o.imm <= 0x233FFF:
                    found.add(o.imm)
            if ins.mnemonic in ("call", "callq"):
                tgt = pe.direct_imm_target(ins)
                if tgt is not None and pe.is_executable(tgt):
                    callees.add(tgt)
    for c in callees:
        if pe.looks_like_function_start(c):
            try:
                b2, o2 = blocks_of(pe, c)
                for a in o2:
                    for ins in b2[a][0]:
                        for o in ins.operands:
                            if o.type == capstone.x86.X86_OP_IMM and 0x230000 <= o.imm <= 0x233FFF:
                                found.add(o.imm)
            except Exception:
                pass
    return sorted(found)


def compare_pair(l_pe, l_entry, r_pe, r_entry):
    lseq = function_sequence(l_pe, l_entry)
    rseq = function_sequence(r_pe, r_entry)
    la = [a for a, _t in lseq]
    ra = [a for a, _t in rseq]
    lt = [t for _a, t in lseq]
    rt = [t for _a, t in rseq]
    sm = difflib.SequenceMatcher(a=lt, b=rt, autojunk=False)
    matched = sum(o[2] - o[1] for o in sm.get_opcodes() if o[0] == "equal")
    first = None
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        first = {
            "tag": tag,
            "x64": (la[i1], lt[i1]) if i1 < len(la) else None,
            "x32": (ra[j1], rt[j1]) if j1 < len(ra) else None,
        }
        break
    return {
        "blocks_x64": len(lseq), "blocks_x32": len(rseq), "blocks_matched": matched,
        "first": first,
        "lseq": lseq, "rseq": rseq,
    }


def fmt_block(block):
    if not block:
        return "-"
    addr, toks = block
    return "0x%x %s" % (addr, " ".join(toks))


def divergence_fields(res):
    f = res["first"]
    if f is None:
        return ("-", "-", "none", "no divergence found")
    x = fmt_block(f["x64"])
    y = fmt_block(f["x32"])
    detail = "%s: x64 %s | x32 %s" % (f["tag"], x, y)
    return (x, y, f["tag"], detail)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def win7_note(pe):
    if pe is None:
        return "absent (not compared)"
    try:
        table = find_drvfn_table(pe)
    except SystemExit:
        table = None
    dlls = sorted({v.split("!")[0].lower() for v in pe.imports.values()})
    wddm = (any("dxgkrnl" in d for d in dlls) or b"atikmdag.pdb" in pe.raw or
            b"WDDM" in pe.raw)
    if table is None and wddm:
        return ("no comparable routine: no DRVFN table (WDDM atikmdag build, no XPDM "
                "DRVFN or HwStartIO IOCTL dispatch)")
    if table is None:
        return "no comparable routine: no DRVFN table"
    return "DRVFN table present; compare manually"


def build_rows(x64_display, x32_display, x64_miniport, x32_miniport, win7_x64, win7_x86):
    d64 = PEImage(x64_display)
    d32 = PEImage(x32_display)
    m64 = PEImage(x64_miniport)
    m32 = PEImage(x32_miniport)
    w64 = PEImage(win7_x64) if win7_x64 and Path(win7_x64).is_file() else None
    w86 = PEImage(win7_x86) if win7_x86 and Path(win7_x86).is_file() else None
    wnote = "win7-x64: %s; win7-x86: %s" % (win7_note(w64), win7_note(w86))

    t64_va, t64 = find_drvfn_table(d64)
    t32_va, t32 = find_drvfn_table(d32)
    comments = [
        "# x64 display %s sha256 %s" % (x64_display, sha256_file(x64_display)),
        "# x32 display %s sha256 %s" % (x32_display, sha256_file(x32_display)),
        "# x64 miniport %s sha256 %s" % (x64_miniport, sha256_file(x64_miniport)),
        "# x32 miniport %s sha256 %s" % (x32_miniport, sha256_file(x32_miniport)),
        "# win7 x64 %s; win7 x86 %s" % (
            ("%s sha256 %s" % (win7_x64, sha256_file(win7_x64))) if w64 else "absent",
            ("%s sha256 %s" % (win7_x86, sha256_file(win7_x86))) if w86 else "absent"),
        "# DRVFN tables: x64 0x%x (%d entries), x32 0x%x (%d entries)" % (
            t64_va, len(t64), t32_va, len(t32)),
        "# comparison: normalized structural tokens (CALL/JCC/JMP/RET/TAILCALL/IOCTL); "
        "non-structural instructions ignored; jump trampolines collapsed; blocks aligned by difflib",
        "# win7: " + wnote,
    ]
    rows = []
    header = ["routine", "role", "x64_entry", "x64_va", "x32_entry", "x32_va",
              "blocks_x64", "blocks_x32", "blocks_matched", "first_divergent_x64",
              "first_divergent_x32", "divergence", "detail", "ioctls_x64", "ioctls_x32",
              "win7"]

    def add_row(routine, role, l_entry, l_va, r_entry, r_va, l_ioctls, r_ioctls,
                l_pe, r_pe):
        res = compare_pair(l_pe, l_va, r_pe, r_va)
        x, y, kind, detail = divergence_fields(res)
        rows.append([
            routine, role, "0x%x" % l_entry, "0x%x" % l_va,
            "0x%x" % r_entry, "0x%x" % r_va,
            str(res["blocks_x64"]), str(res["blocks_x32"]), str(res["blocks_matched"]),
            x, y, kind, detail,
            ",".join("0x%x" % c for c in l_ioctls) or "-",
            ",".join("0x%x" % c for c in r_ioctls) or "-",
            wnote,
        ])

    # display DLL routines (DRVFN table)
    for idx, name in ((0, "DrvEnablePDEV"), (3, "DrvEnableSurface"), (5, "DrvAssertMode")):
        if idx not in t64 or idx not in t32:
            raise SystemExit("DRVFN index %d (%s) missing from a display image" % (idx, name))
        x_entry, y_entry = t64[idx], t32[idx]
        lw = resolve_display_wrapper(d64, x_entry)
        rw = resolve_display_wrapper(d32, y_entry)
        if lw is not None or rw is not None:
            if lw is None or rw is None:
                raise SystemExit("wrapper resolution mismatch for %s" % name)
            # primary comparison is the feature-enabled (taken) implementation
            l_va, r_va = lw[0], rw[0]
            add_row(name, "display DRVFN[%d] wrapper 0x%x/0x%x feature path" % (
                idx, x_entry, y_entry),
                x_entry, l_va, y_entry, r_va,
                direct_ioctls(d64, l_va), direct_ioctls(d32, r_va), d64, d32)
            comments.append(
                "# %s wrappers dispatch on a feature bit: x64 0x%x taken->0x%x else->0x%x; "
                "x32 0x%x taken->0x%x else->0x%x" % (
                    name, x_entry, lw[0], lw[1], y_entry, rw[0], rw[1]))
            base_res = compare_pair(d64, lw[1], d32, rw[1])
            bx, by, bk, bd = divergence_fields(base_res)
            comments.append(
                "# %s base path x64 0x%x vs x32 0x%x: blocks %d/%d matched %d; %s" % (
                    name, lw[1], rw[1], base_res["blocks_x64"], base_res["blocks_x32"],
                    base_res["blocks_matched"],
                    "no divergence found" if bk == "none" else "first divergence " + bd))
        else:
            l_va, r_va = x_entry, y_entry
            add_row(name, "display DRVFN[%d]" % idx, x_entry, l_va, y_entry, r_va,
                    direct_ioctls(d64, l_va), direct_ioctls(d32, r_va), d64, d32)
    # miniport mode IOCTL handlers
    for ioctl in (0x230400, 0x230404, 0x23040C, 0x230458, 0x230474):
        if ioctl not in MINIPORT_MODES["x64"] or ioctl not in MINIPORT_MODES["x32"]:
            raise SystemExit("no handler for IOCTL 0x%x" % ioctl)
        lv = MINIPORT_MODES["x64"][ioctl]
        rv = MINIPORT_MODES["x32"][ioctl]
        if not m64.is_executable(lv) or not m32.is_executable(rv):
            raise SystemExit("handler address outside code for IOCTL 0x%x" % ioctl)
        add_row(MODE_IOCTLS[ioctl], "miniport mode IOCTL 0x%x" % ioctl,
                lv, lv, rv, rv, [ioctl], [ioctl], m64, m32)
    # private display-path IOCTLs whose miniport handlers the display routines reach
    for ioctl in DISPLAY_PATH_IOCTLS:
        lv = MINIPORT_MODES["x64"][ioctl]
        rv = MINIPORT_MODES["x32"][ioctl]
        add_row("display-issued IOCTL 0x%x" % ioctl,
                "miniport handler for a private IOCTL issued by the display path",
                lv, lv, rv, rv, [ioctl], [ioctl], m64, m32)

    out = list(comments)
    out.append("\t".join(header))
    for r in rows:
        out.append("\t".join(r))
    return "\n".join(out) + "\n", rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--x64-display", default=str(DEFAULT_X64_DISPLAY))
    ap.add_argument("--x32-display", default=str(DEFAULT_X32_DISPLAY))
    ap.add_argument("--x64-miniport", default=str(DEFAULT_X64_MINIPORT))
    ap.add_argument("--x32-miniport", default=str(DEFAULT_X32_MINIPORT))
    ap.add_argument("--win7-x64", default=str(DEFAULT_WIN7_X64))
    ap.add_argument("--win7-x86", default=str(DEFAULT_WIN7_X86))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    text, _rows = build_rows(args.x64_display, args.x32_display, args.x64_miniport,
                             args.x32_miniport, args.win7_x64, args.win7_x86)
    if args.out:
        Path(args.out).write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
