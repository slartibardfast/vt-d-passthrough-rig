#!/usr/bin/env python3
"""xpdm-map.py - the XPDM entry-point map of an ati2mtag miniport image.

In the Windows XP x64 XPDM display-driver model the miniport (`ati2mtag.sys`) hands the VideoPort
driver a VIDEO_HW_INITIALIZATION_DATA structure from DriverEntry; the video port calls those
callbacks in defined run contexts: HwInterrupt is the DIRQL ISR, DPC routines and the timer
callback run at DISPATCH_LEVEL, and the remaining callbacks are passive calls from the video port.
A DPC registration (KeInitializeDpc), a synchronize routine (VideoPortSynchronizeExecution) and a
system thread start routine (PsCreateSystemThread) are the other roots. This tool reads the
structure DriverEntry builds, finds those registration sites, and tags every function reachable
from each root with that root's context. A function reached from two contexts carries both tags
(one row per context).

Addresses are module-relative (RVAs, the `ati2mtag+0x...` form). The image base is the PE's
preferred base. The tool names each field at its WDK offset for the x64 layout of
VIDEO_HW_INITIALIZATION_DATA (Windows Server 2003 SP1 DDK / XP x64 video.h; field order and types
checked against learn.microsoft.com/ddi/video/ns-video-_video_hw_initialization_data):

  0x00 ULONG HwInitDataSize            0x04 INTERFACE_TYPE AdapterInterfaceType
  0x08 HwFindAdapter                   0x10 HwInitialize
  0x18 HwInterrupt                     0x20 HwStartIO
  0x28 ULONG HwDeviceExtensionSize     0x2c ULONG StartingDeviceNumber
  0x30 HwResetHw                       0x38 HwTimer
  0x40 HwStartDma                      0x48 HwSetPowerState
  0x50 HwGetPowerState                 0x58 HwGetVideoChildDescriptor
  0x60 HwQueryInterface                0x68 ULONG HwChildDeviceExtensionSize
  0x70 HwLegacyResourceList            0x78 ULONG HwLegacyResourceCount
  0x80 HwGetLegacyResources            0x88 BOOLEAN AllowEarlyEnumeration
  0x8c ULONG Reserved                  total 0x90 bytes

Call-graph edges are direct calls and tail jumps, contiguous-fragment fallthrough, and
address-taken edges (a function that loads a code pointer with a rip-relative lea passes it to a
callee or stores it): indirect dispatch through runtime object vtables is not resolved, so the
address-taken edge is an over-approximation, and the evidence column says so ("address taken in
+0x...").

Output: a tab-separated map, work/maps/xpdm-<image sha256 prefix>.tsv (or --out PATH), with
columns address, name, context, root, evidence. Comment lines ('#') carry the image digest, the
initialization structure's fields and values, registration sites whose argument is dynamic (named
with the reason, never dropped), and absent API imports.

Usage: xpdm-map.py --image <ati2mtag.sys> [--out PATH]
"""
import argparse
import bisect
import hashlib
import os
import struct
import sys

import capstone

RIG = os.path.dirname(os.path.abspath(__file__))
RING_NOTE = "references ring +0x600880"     # named in plan/0012's hang signature

# VIDEO_HW_INITIALIZATION_DATA, x64 XP DDK layout (see the module docstring).
INIT_FIELDS = [
    (0x00, 4, "HwInitDataSize", False),
    (0x04, 4, "AdapterInterfaceType", False),
    (0x08, 8, "HwFindAdapter", True),
    (0x10, 8, "HwInitialize", True),
    (0x18, 8, "HwInterrupt", True),
    (0x20, 8, "HwStartIO", True),
    (0x28, 4, "HwDeviceExtensionSize", False),
    (0x2c, 4, "StartingDeviceNumber", False),
    (0x30, 8, "HwResetHw", True),
    (0x38, 8, "HwTimer", True),
    (0x40, 8, "HwStartDma", True),
    (0x48, 8, "HwSetPowerState", True),
    (0x50, 8, "HwGetPowerState", True),
    (0x58, 8, "HwGetVideoChildDescriptor", True),
    (0x60, 8, "HwQueryInterface", True),
    (0x68, 4, "HwChildDeviceExtensionSize", False),
    (0x70, 8, "HwLegacyResourceList", True),
    (0x78, 4, "HwLegacyResourceCount", False),
    (0x80, 8, "HwGetLegacyResources", True),
    (0x88, 1, "AllowEarlyEnumeration", False),
    (0x8c, 4, "Reserved", False),
]

# Callback fields whose run context differs from "passive call from VideoPort".
CALLBACK_CONTEXT = {
    "HwInterrupt": "ISR (DIRQL)",
    "HwTimer": "DPC (DISPATCH_LEVEL)",
}

CTX_PASSIVE = "passive call from VideoPort"
CTX_ISR = "ISR (DIRQL)"
CTX_DPC = "DPC (DISPATCH_LEVEL)"
CTX_THREAD = "system thread (PASSIVE_LEVEL)"

# Imports whose call registers a callback; each API's callback argument.
REGISTER_APIS = {
    "PsCreateSystemThread": ("stack", 0x28, CTX_THREAD),      # 6th arg StartRoutine
    "KeInitializeDpc": ("reg", "rdx", CTX_DPC),               # 2nd arg DeferredRoutine
    "VideoPortSynchronizeExecution": ("reg", "r8", CTX_ISR),   # 3rd arg SynchronizeRoutine
}
ABSENT_APIS = ("VideoPortQueueDpc", "VideoPortStartTimer", "VideoPortCreateEvent")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def canon_reg(name):
    """Canonical 64-bit name of any x86-64 GPR name."""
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


class PE:
    def __init__(self, path):
        self.path = path
        self.img = open(path, "rb").read()
        self.sha256 = sha256_file(path)
        self.pe = struct.unpack_from("<I", self.img, 0x3C)[0]
        if self.img[self.pe:self.pe + 4] != b"PE\0\0":
            raise SystemExit("%s carries no PE signature" % path)
        self.nsec = struct.unpack_from("<H", self.img, self.pe + 6)[0]
        self.opt = self.pe + 24
        self.optsz = struct.unpack_from("<H", self.img, self.pe + 20)[0]
        self.magic = struct.unpack_from("<H", self.img, self.opt)[0]
        self.base = struct.unpack_from("<Q" if self.magic == 0x20B else "<I",
                                       self.img, self.opt + 24)[0]
        self.entry = struct.unpack_from("<I", self.img, self.opt + 16)[0]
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

    def rva2off(self, rva):
        for _n, va, vsz, ro, rsz in self.secs:
            if va <= rva < va + max(vsz, rsz):
                return ro + (rva - va)
        return None

    def off2rva(self, off):
        for _n, va, _vsz, ro, rsz in self.secs:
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
            _oft, _t, _f, nrva, trva = struct.unpack_from("<IIIII", self.img, off)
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
        if not rva:
            return {}
        off = self.rva2off(rva)
        pd = {}
        for i in range(sz // 12):
            b, e, u = struct.unpack_from("<III", self.img, off + i * 12)
            pd[b] = (e, u)
        return pd


class Map:
    def __init__(self, path):
        self.pe = PE(path)
        self.md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self.md.detail = True
        self.begin_of = {b: e for b, (e, _u) in self.pe.pdata.items()}
        self.starts = sorted(self.begin_of)
        self.edges = {}        # fragment begin -> {target begin: first call site rva}
        self.imports_at = {}   # fragment begin -> [(site rva, "dll!name")]
        self.data_refs = {}    # fragment begin -> set(rva)
        self._build_graph()

    # -- function lookup ------------------------------------------------------
    def fragment_of(self, rva):
        i = bisect.bisect_right(self.starts, rva) - 1
        if i >= 0 and rva < self.begin_of[self.starts[i]]:
            return self.starts[i]
        return None

    def _disasm(self, start, end):
        off = self.pe.rva2off(start)
        endoff = self.pe.rva2off(end)
        if off is None or endoff is None or endoff <= off:
            return []
        return list(self.md.disasm(self.pe.img[off:endoff], 0x10000 + start))

    # -- call graph over the .pdata fragments --------------------------------
    def _build_graph(self):
        pe = self.pe
        for b in self.starts:
            e = self.begin_of[b]
            edges = {}
            imps = []
            refs = set()
            insns = self._disasm(b, e)
            for ins in insns:
                mn = ins.mnemonic
                ops = ins.operands or []
                if mn in ("call", "jmp") and ops:
                    op = ops[0]
                    if op.type == 2:   # direct relative target
                        tgt = (op.imm - 0x10000) & 0xFFFFFFFFFFFFFFFF
                        fr = self.fragment_of(tgt) if 0 <= tgt < 0x10000000 else None
                        if fr is not None and fr != b:
                            site = ins.address - 0x10000
                            kind = "call" if mn == "call" else "jmp"
                            ret = site + len(ins.bytes) if kind == "call" else None
                            edges.setdefault(fr, (kind, site, ret))
                    elif op.type == 3 and op.mem.base == capstone.x86.X86_REG_RIP:
                        trva = ins.address + ins.size + op.mem.disp - 0x10000
                        if trva in pe.imports:
                            imps.append((ins.address - 0x10000, pe.imports[trva]))
                        else:
                            refs.add(trva)
                for op in ops:
                    if (op.type == 3 and op.mem.base == capstone.x86.X86_REG_RIP
                            and mn not in ("call", "jmp")):
                        trva = ins.address + ins.size + op.mem.disp - 0x10000
                        refs.add(trva)
                        if trva in pe.pdata and trva != b:
                            edges.setdefault(trva, ("taken", ins.address - 0x10000, None))
            # fallthrough into the next contiguous fragment
            if e in self.begin_of and insns:
                last = insns[-1]
                falls = not (last.mnemonic == "jmp" and last.operands
                             and last.operands[0].type == 2)
                if last.mnemonic in ("ret", "int3"):
                    falls = False
                if falls:
                    edges.setdefault(e, ("falls through", None, None))
            self.edges[b] = edges
            self.imports_at[b] = imps
            self.data_refs[b] = refs

    def ensure_fragment(self, rva):
        """A root may sit outside .pdata (a leaf with no unwind entry): disassemble it as a node."""
        if self.fragment_of(rva) is not None:
            return
        insns = []
        end = rva + 0x40
        for ins in self.md.disasm(self.pe.img[self.pe.rva2off(rva):], 0x10000 + rva):
            insns.append(ins)
            if ins.mnemonic in ("ret", "int3"):
                end = ins.address - 0x10000 + ins.size
                break
        self.begin_of[rva] = end
        self.starts = sorted(self.begin_of)
        edges = {}
        if end in self.begin_of:
            edges[end] = ("falls through", None, None)
        self.edges[rva] = edges
        self.imports_at[rva] = []
        self.data_refs[rva] = set()

    # -- DriverEntry and its VIDEO_HW_INITIALIZATION_DATA ---------------------
    def driver_entry(self):
        """The real DriverEntry: follow a jmp thunk or an INIT entry stub's tail jmp to its body."""
        pe = self.pe
        rva = pe.entry

        def first_jmp(addr, limit):
            off = pe.rva2off(addr)
            for ins in self.md.disasm(pe.img[off:off + limit], 0x10000 + addr):
                if ins.mnemonic == "jmp" and ins.operands and ins.operands[0].type == 2:
                    tgt = ins.operands[0].imm - 0x10000
                    if self.fragment_of(tgt) is not None:
                        return tgt
                if ins.mnemonic in ("ret", "int3"):
                    return None
            return None

        # an unpaged thunk: the first instruction is jmp
        for _ in range(8):
            off = pe.rva2off(rva)
            ins = next(self.md.disasm(pe.img[off:off + 16], 0x10000 + rva), None)
            if ins is not None and ins.mnemonic == "jmp" and ins.operands \
                    and ins.operands[0].type == 2:
                rva = ins.operands[0].imm - 0x10000
                continue
            break
        # an INIT entry stub (not in .pdata): its tail jmp lands on the body
        if self.fragment_of(rva) is None:
            tgt = first_jmp(rva, 0x200)
            if tgt is not None:
                rva = tgt
        return rva

    def read_init_struct(self):
        """The structure DriverEntry builds: fields at [rsp+base+off] before VideoPortInitialize."""
        pe = self.pe
        entry = self.driver_entry()
        fr = self.fragment_of(entry)
        start = fr if fr is not None else entry
        # disassemble the contiguous chain of fragments from DriverEntry
        end = self.begin_of[start]
        while end in self.begin_of and self.begin_of[end] > end:
            end = self.begin_of[end]
        insns = self._disasm(start, end)
        vpi_call = None
        for i, ins in enumerate(insns):
            if ins.mnemonic == "call" and ins.operands and ins.operands[0].type == 3 \
                    and ins.operands[0].mem.base == capstone.x86.X86_REG_RIP:
                trva = ins.address + ins.size + ins.operands[0].mem.disp - 0x10000
                if pe.imports.get(trva, "").endswith("!VideoPortInitialize"):
                    vpi_call = i
                    break
        if vpi_call is None:
            raise SystemExit("DriverEntry (sub_%x) does not call VideoPortInitialize" % entry)
        # struct base: last `lea r8, [rsp+disp]` before the call
        base = None
        for ins in insns[:vpi_call][::-1]:
            if ins.mnemonic == "lea" and len(ins.operands) == 2 \
                    and ins.operands[0].type == 1 and ins.operands[0].size == 8 \
                    and ins.operands[1].type == 3 \
                    and ins.operands[1].mem.base == capstone.x86.X86_REG_RSP \
                    and canon_reg(ins.reg_name(ins.operands[0].reg)) == "r8":
                base = ins.operands[1].mem.disp
                break
        if base is None:
            raise SystemExit("DriverEntry does not pass a stack structure to VideoPortInitialize")
        size = 0x90
        regs = {}
        fields = {}
        evidence = {}
        for ins in insns:
            mn = ins.mnemonic
            ops = ins.operands or []
            if mn == "lea" and len(ops) == 2 and ops[0].type == 1 and ops[1].type == 3 \
                    and ops[1].mem.base == capstone.x86.X86_REG_RIP:
                regs[canon_reg(ins.reg_name(ops[0].reg))] = (
                    ins.address + ins.size + ops[1].mem.disp - 0x10000)
            elif mn == "mov" and len(ops) == 2 and ops[0].type == 3 \
                    and ops[0].mem.base == capstone.x86.X86_REG_RSP:
                disp = ops[0].mem.disp
                if base <= disp < base + size:
                    off = disp - base
                    if ops[1].type == 1:
                        r = canon_reg(ins.reg_name(ops[1].reg))
                        if r in regs:
                            fields[off] = ("ptr", regs[r])
                            evidence[off] = "store at +0x%x" % (ins.address - 0x10000)
                    elif ops[1].type == 2:
                        fields[off] = ("imm", ops[1].imm)
                        evidence[off] = "immediate at +0x%x" % (ins.address - 0x10000)
                        if off == 0 and 0 < ops[1].imm <= 0x200:
                            size = ops[1].imm
            elif mn in ("xor", "add", "sub", "and", "or", "shl", "shr") and ops \
                    and ops[0].type == 1:
                regs.pop(canon_reg(ins.reg_name(ops[0].reg)), None)
        for ins in insns[:vpi_call]:
            if ins.mnemonic == "call":
                # call clobbers volatile registers; keep only the non-volatile we track loosely
                for r in ("rax", "rcx", "rdx", "r8", "r9", "r10", "r11"):
                    regs.pop(r, None)
        return {"entry": entry, "struct_base": base, "size": size,
                "fields": fields, "evidence": evidence,
                "call_site": insns[vpi_call].address - 0x10000}

    # -- registration call sites ---------------------------------------------
    def _resolve_reg(self, insns, idx, reg, depth=0):
        """Resolve `reg` at instruction index `idx` to a constant RVA, or a named reason."""
        reg = canon_reg(reg)
        if depth > 6:
            return None, "register chain too deep"
        for j in range(idx, -1, -1):
            ins = insns[j]
            try:
                _, written = ins.regs_access()
            except Exception:
                written = ()
            names = {canon_reg(ins.reg_name(r)) for r in written}
            if reg not in names:
                continue
            ops = ins.operands or []
            if ins.mnemonic == "lea" and len(ops) == 2 and ops[0].type == 1 \
                    and ops[1].type == 3 and ops[1].mem.base == capstone.x86.X86_REG_RIP:
                if canon_reg(ins.reg_name(ops[0].reg)) == reg:
                    return (ins.address + ins.size + ops[1].mem.disp - 0x10000,
                            "lea at +0x%x" % (ins.address - 0x10000))
            if ins.mnemonic == "mov" and len(ops) == 2 and ops[0].type == 1 \
                    and ops[1].type == 2:
                if canon_reg(ins.reg_name(ops[0].reg)) == reg:
                    return ops[1].imm, "mov imm at +0x%x" % (ins.address - 0x10000)
            if ins.mnemonic == "mov" and len(ops) == 2 and ops[0].type == 1 \
                    and ops[1].type == 1:
                if canon_reg(ins.reg_name(ops[0].reg)) == reg:
                    src = canon_reg(ins.reg_name(ops[1].reg))
                    if src == reg:
                        continue
                    return self._resolve_reg(insns, j - 1, src, depth + 1)
            if ins.mnemonic == "mov" and len(ops) == 2 and ops[0].type == 1 \
                    and ops[1].type == 3:
                return None, "%s %s at +0x%x (loaded at run time)" % (
                    ins.mnemonic, ins.op_str, ins.address - 0x10000)
            return None, "%s %s at +0x%x" % (ins.mnemonic, ins.op_str, ins.address - 0x10000)
        return None, "no write to %s before the call" % reg

    def _resolve_call_arg(self, insns, call_idx, kind, spec):
        if kind == "reg":
            return self._resolve_reg(insns, call_idx - 1, spec)
        # stack slot: last store to [rsp+disp] before the call
        for j in range(call_idx - 1, -1, -1):
            ins = insns[j]
            ops = ins.operands or []
            if ins.mnemonic == "mov" and len(ops) == 2 and ops[0].type == 3 \
                    and ops[0].mem.base == capstone.x86.X86_REG_RSP \
                    and ops[0].mem.disp == spec:
                if ops[1].type == 1:
                    return self._resolve_reg(insns, j - 1, ins.reg_name(ops[1].reg))
                if ops[1].type == 2:
                    return ops[1].imm, "mov imm at +0x%x" % (ins.address - 0x10000)
                return None, "unsupported store at +0x%x" % (ins.address - 0x10000)
        return None, "no store to [rsp+0x%x] before the call" % spec

    def registration_sites(self):
        """Every call to a callback-registering import, with its resolved callback or reason."""
        sites = []
        for b in self.starts:
            insns = self._disasm(b, self.begin_of[b])
            for i, ins in enumerate(insns):
                if ins.mnemonic != "call" or not ins.operands or ins.operands[0].type != 3:
                    continue
                if ins.operands[0].mem.base != capstone.x86.X86_REG_RIP:
                    continue
                trva = ins.address + ins.size + ins.operands[0].mem.disp - 0x10000
                name = self.pe.imports.get(trva)
                if not name:
                    continue
                api = name.split("!", 1)[1]
                if api not in REGISTER_APIS:
                    continue
                kind, spec, ctx = REGISTER_APIS[api]
                value, why = self._resolve_call_arg(insns, i, kind, spec)
                sites.append({"api": api, "site": ins.address - 0x10000, "caller": b,
                              "value": value, "why": why, "context": ctx})
        return sites

    # -- reachability ---------------------------------------------------------
    def reach(self, roots):
        """BFS per root. Returns per-fragment context -> {root label: evidence}."""
        out = {}     # frag -> {context: {"roots": [..], "evidence": str}}
        for root in roots:
            addr = root["address"]
            self.ensure_fragment(addr)
            fr = self.fragment_of(addr)
            ctx = root["context"]
            prev = {fr: (None, None)}
            queue = [fr]
            order = [fr]
            while queue:
                cur = queue.pop(0)
                for tgt, edge in sorted(self.edges.get(cur, {}).items()):
                    if tgt not in prev:
                        prev[tgt] = (cur, edge)
                        queue.append(tgt)
                        order.append(tgt)
            for node in order:
                if node not in out:
                    out[node] = {}
                cell = out[node].setdefault(ctx, {"roots": [], "evidence": []})
                if root["label"] not in cell["roots"]:
                    cell["roots"].append(root["label"])
                if node == fr:
                    ev = root["evidence"]
                else:
                    parent, (kind, site, ret) = prev[node]
                    if kind == "call":
                        ev = "called from +0x%x at +0x%x (return +0x%x)" % (parent, site, ret)
                    elif kind == "jmp":
                        ev = "tail-jumped from +0x%x at +0x%x" % (parent, site)
                    elif kind == "taken":
                        ev = "address taken in +0x%x at +0x%x" % (parent, site)
                    else:
                        ev = "falls through from +0x%x" % parent
                if ev not in cell["evidence"]:
                    cell["evidence"].append(ev)
        return out

    # -- the map --------------------------------------------------------------
    def build(self, out_path):
        pe = self.pe
        entry = self.driver_entry()
        init = self.read_init_struct()
        roots = []
        for off, size, name, is_ptr in INIT_FIELDS:
            if not is_ptr:
                continue
            f = init["fields"].get(off)
            if not f or f[0] != "ptr":
                continue
            val = f[1]
            ctx = CALLBACK_CONTEXT.get(name, CTX_PASSIVE)
            roots.append({
                "address": val, "name": name, "context": ctx,
                "label": "VIDEO_HW_INITIALIZATION_DATA+0x%02x" % off,
                "evidence": "DriverEntry sub_%x stored %s at +0x%02x (%s)" % (
                    entry, name, off, init["evidence"].get(off, "")),
            })
        sites = self.registration_sites()
        comments = []
        for s in sites:
            label = "%s@+0x%x" % (s["api"], s["site"])
            if s["value"] is not None:
                roots.append({
                    "address": s["value"], "name": "%s callback" % s["api"], "context": s["context"],
                    "label": label,
                    "evidence": "%s start/callback resolved by %s; caller sub_%x calls it at +0x%x" % (
                        label, s["why"], s["caller"], s["site"]),
                })
            else:
                comments.append("# unresolved %s at +0x%x in sub_%x: %s" % (
                    s["api"], s["site"], s["caller"], s["why"]))
        for api in ABSENT_APIS:
            if not any(n.split("!", 1)[1] == api for n in pe.imports.values()):
                comments.append("# import absent: %s (not in this image's import table)" % api)
        reach = self.reach(roots)
        rows = []
        for node in sorted(reach):
            # root names for this node
            names = []
            for r in roots:
                if self.fragment_of(r["address"]) == node and r["name"] not in names:
                    names.append(r["name"])
            name = ";".join(names) if names else "sub_%x" % node
            for ctx in sorted(reach[node]):
                cell = reach[node][ctx]
                ev = "; ".join(cell["evidence"])
                markers = []
                refs = sorted(x for x in self.data_refs.get(node, set()) if x >= 0x1000)
                if 0x600880 in refs:
                    markers.append(RING_NOTE)
                shown = refs[:24]
                if shown:
                    markers.append("refs " + ",".join("+0x%x" % r for r in shown)
                                   + (",+%d more" % (len(refs) - len(shown)) if len(refs) > len(shown) else ""))
                for site, imp in self.imports_at.get(node, []):
                    if imp.endswith("!KeWaitForSingleObject"):
                        markers.append("calls KeWaitForSingleObject@+0x%x" % site)
                    elif imp.endswith("!KeSetEvent"):
                        markers.append("calls KeSetEvent@+0x%x" % site)
                if markers:
                    ev += "; " + "; ".join(markers)
                rows.append((node, name, ctx, ";".join(cell["roots"]), ev))
        rows.sort(key=lambda r: (r[0], r[2]))
        lines = []
        lines.append("# xpdm-map image %s" % os.path.basename(pe.path))
        lines.append("# sha256 %s base 0x%x entry +0x%x driver-entry +0x%x" % (
            pe.sha256, pe.base, pe.entry, entry))
        lines.append("# init-struct VIDEO_HW_INITIALIZATION_DATA (x64 XP DDK video.h) "
                     "at rsp+0x%x, %d bytes, VideoPortInitialize@+0x%x" % (
                         init["struct_base"], init["size"], init["call_site"]))
        for off, size, name, is_ptr in INIT_FIELDS:
            f = init["fields"].get(off)
            if f is None:
                val = "(unset)"
            elif f[0] == "ptr":
                val = "+0x%x" % f[1]
            else:
                val = "0x%x" % f[1]
            lines.append("# init-struct +0x%02x %-26s %s" % (off, name, val))
        lines.extend(comments)
        lines.append("address\tname\tcontext\troot\tevidence")
        for node, name, ctx, root, ev in rows:
            lines.append("+0x%x\t%s\t%s\t%s\t%s" % (node, name, ctx, root, ev))
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        tmp = out_path + ".tmp"
        with open(tmp, "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, out_path)
        return {"path": out_path, "rows": len(rows), "roots": len(roots),
                "entry": entry, "init": init, "sites": sites, "comments": comments}


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", default=None)
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    if not os.path.isfile(a.image):
        print("input error: %s is not a file" % a.image, file=sys.stderr)
        return 2
    m = Map(a.image)
    sha = m.pe.sha256
    out = a.out or os.path.join(RIG, "work", "maps", "xpdm-%s.tsv" % sha[:8])
    res = m.build(out)
    print("wrote %s (%d rows, %d roots)" % (res["path"], res["rows"], res["roots"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
