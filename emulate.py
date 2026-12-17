#!/usr/bin/env python3
"""emulate.py - the emulation harness (plan/0012#the-emulation-harness).

Runs one driver function in Unicorn x86-64 emulation against the real image
bytes: the PE sections mapped at the image's own base, a stack, a stubbed
import page, optional MMIO (the four SMC index/data pairs over a register
file), and a VBIOS image loader. Every stop is named: `returned` (the
sentinel return address was reached, with registers), `stopped_at` (a code
address L asked to observe), `stubbed` accounting for intercepted calls, or
`capped`. Nothing here executes on the card; the window only confirms what
the harness already showed.

Usage (tests): tests/test_emulate_upload_guard.py, tests/test_emulate_harness.py
"""
import bisect
import hashlib
import struct

import capstone
import unicorn
import unicorn.x86_const

UC_ARCH = unicorn.UC_ARCH_X86
UC_MODE = unicorn.UC_MODE_64
UcError = unicorn.UcError

STACK_BASE = 0x7FF000000000
STACK_SIZE = 0x100000
SCRATCH_BASE = 0x7FF100000000
SCRATCH_SIZE = 0x10000
MMIO_BASE = 0xFEE00000
MMIO_SIZE = 0x40000            # BAR5-sized window for the SMC pairs
RETURN_SENTINEL = 0x7FF200000000
IMPORT_BASE = 0x7FF300000000   # stubbed imports live here


class EmulationError(Exception):
    pass


class StubCall:
    """One intercepted call: the stub address, the integer register file."""

    def __init__(self, addr, rcx, rdx, r8, r9):
        self.addr = addr
        self.rcx = rcx
        self.rdx = rdx
        self.r8 = r8
        self.r9 = r9

    def __repr__(self):
        return "StubCall(addr=0x%x, rcx=0x%x, rdx=0x%x, r8=0x%x, r9=0x%x)" % (
            self.addr, self.rcx, self.rdx, self.r8, self.r9)


class SMCBus:
    """The four SMC index/data pairs (BAR5 0x200..0x21c) over a register file.

    An index write remembers the SMC address the pair is aimed at; a data
    write records (pair, smc_address, value) and updates the register file;
    a data read returns the register file's current dword. Everything else
    in the window is a plain dword file.
    """

    PAIR_STRIDE = 8
    PAIRS = 4

    def __init__(self):
        self.index = [0] * self.PAIRS
        self.regfile = {}
        self.writes = []          # (pair, smc_address, value)
        self.reads = []           # (pair, smc_address)

    def _pair_of(self, offset):
        off = offset - 0x200
        if off < 0 or off >= self.PAIRS * self.PAIR_STRIDE:
            return None
        return off // self.PAIR_STRIDE, off % self.PAIR_STRIDE

    def write(self, offset, value, size):
        if size != 4:
            raise EmulationError("smc bus: only dword writes are modelled")
        p = self._pair_of(offset)
        if p is None:
            self.regfile[offset] = value
            return
        pair, half = p
        if half == 0:
            self.index[pair] = value
        else:
            addr = self.index[pair]
            self.regfile[addr] = value
            self.writes.append((pair, addr, value))

    def read(self, offset, size):
        if size != 4:
            raise EmulationError("smc bus: only dword reads are modelled")
        p = self._pair_of(offset)
        if p is None:
            return self.regfile.get(offset, 0)
        pair, half = p
        if half == 0:
            return self.index[pair]
        addr = self.index[pair]
        self.reads.append((pair, addr))
        return self.regfile.get(addr, 0)


def load_vbios(rom):
    """Validate and return a VBIOS image (bytes).

    The law is the ROM header's own: 0x55 0xAA at offset 0 and a x86 init
    entry. A real card image is ingested through evidence-import; tests use
    a synthetic header. Missing or malformed evidence fails closed.
    """
    if not rom or len(rom) < 0x200:
        raise EmulationError("vbios: image is empty or shorter than a header")
    if rom[0:2] != b"\x55\xaa":
        raise EmulationError("vbios: the image carries no PCIR-era 0x55AA header")
    return rom


class Harness:
    """One emulation run against one PE image's mapped sections."""

    def __init__(self, image, base=None, smc_bus=None, coverage=False):
        self.image = image
        self.pe, nsec, opt, optsz, magic = self._pe_header(image)
        self.base = base if base is not None else struct.unpack_from(
            "<Q" if magic == 0x20B else "<I", image, opt + 24)[0]
        self.file_to_va = {}      # section file start -> VA start
        self.uc = unicorn.Uc(UC_ARCH, UC_MODE)
        self.stubs = []
        self.stop_at_addrs = set()
        self.stop_reason = None
        self.stop_regs = None
        self.smc_bus = smc_bus
        self.coverage_on = bool(coverage)
        self.cov_blocks = set()
        self.cov_functions = set()
        self.cov_edges = set()
        self.cov_calls = set()      # (from_block, site, target, kind)
        self.cov_indirect = set()   # (from_block, site, target)
        self._cov_prev = None
        self._cov_terms = {}
        self._cov_md = None
        self._cov_pdata = []
        self._cov_pdata_starts = []
        if self.coverage_on:
            self._cov_pdata = self._parse_pdata(image, opt, optsz, magic)
            self._cov_pdata_starts = [f[0] for f in self._cov_pdata]
        self._mapped_sections(image, nsec, opt, optsz)
        self.uc.mem_map(STACK_BASE, STACK_SIZE)
        self.uc.mem_map(SCRATCH_BASE, SCRATCH_SIZE)
        self.uc.mem_map(IMPORT_BASE, 0x1000)
        self.uc.mem_map(RETURN_SENTINEL & ~0xFFF, 0x1000)
        self.uc.mem_write(RETURN_SENTINEL, b"\xf4")   # hlt: reaching it stops the run
        self.sp = STACK_BASE + STACK_SIZE - 0x1000
        self.calls = []
        self.mmio_errors = []
        self._count = 0
        self.instruction_cap = 200000
        self._stub_names = {}
        self.iat_slots = {}
        if smc_bus is not None:
            self.uc.mmio_map(MMIO_BASE, MMIO_SIZE,
                             self._mmio_read, None, self._mmio_write, None)
        self.uc.hook_add(unicorn.UC_HOOK_CODE, self._on_code)
        self.uc.hook_add(unicorn.UC_HOOK_CODE, self._on_code_stub)
        self.uc.hook_add(unicorn.UC_HOOK_CODE, self._on_stub_ret)
        self.uc.hook_add(unicorn.UC_HOOK_CODE, self._on_cap)
        self.uc.hook_add(unicorn.UC_HOOK_MEM_READ_UNMAPPED | unicorn.UC_HOOK_MEM_WRITE_UNMAPPED |
                         unicorn.UC_HOOK_MEM_FETCH_UNMAPPED, self._on_invalid)
        if self.coverage_on:
            self.uc.hook_add(unicorn.UC_HOOK_BLOCK, self._on_block)

    # -- PE mapping ---------------------------------------------------------
    @staticmethod
    def _pe_header(image):
        pe = struct.unpack_from("<I", image, 0x3C)[0]
        if image[pe:pe + 4] != b"PE\0\0":
            raise EmulationError("image carries no PE signature")
        opt = pe + 24
        magic = struct.unpack_from("<H", image, opt)[0]
        if magic not in (0x10B, 0x20B):
            raise EmulationError("unknown optional-header magic 0x%x" % magic)
        return pe, struct.unpack_from("<H", image, pe + 6)[0], opt, \
            struct.unpack_from("<H", image, pe + 20)[0], magic

    def _mapped_sections(self, image, nsec, opt, optsz):
        page = 0x1000
        for i in range(nsec):
            o = opt + optsz + i * 40
            vsz, va, rsz, ro = struct.unpack_from("<IIII", image, o + 8)
            if rsz == 0:
                continue
            image_va = self.base + va
            start = image_va & ~(page - 1)
            end = (image_va + vsz + page - 1) & ~(page - 1)
            try:
                self.uc.mem_map(start, end - start)
            except unicorn.UcError:
                pass
            self.uc.mem_write(image_va, bytes(image[ro:ro + rsz]))
            self.file_to_va[ro] = image_va

    def va_of_file(self, file_off):
        """The VA of a packed-file offset, through the section table."""
        best = None
        for ro, va in sorted(self.file_to_va.items()):
            if ro <= file_off and (best is None or ro > best[0]):
                best = (ro, va)
        if best is None:
            raise EmulationError("file offset 0x%x is not in a mapped section" % file_off)
        return best[1] + (file_off - best[0])

    def _stop_regs(self, uc):
        c = unicorn.x86_const
        return {"RCX": uc.reg_read(c.UC_X86_REG_RCX), "RDX": uc.reg_read(c.UC_X86_REG_RDX),
                "R8": uc.reg_read(c.UC_X86_REG_R8), "R9": uc.reg_read(c.UC_X86_REG_R9),
                "RAX": uc.reg_read(c.UC_X86_REG_RAX), "RSP": uc.reg_read(c.UC_X86_REG_RSP)}

    # -- MMIO ---------------------------------------------------------------
    def _mmio_read(self, uc, offset, size, _user):
        if self.smc_bus is None:
            return 0
        try:
            return self.smc_bus.read(offset, size) & ((1 << (size * 8)) - 1)
        except EmulationError:
            self.mmio_errors.append(("read", offset, size))
            return 0

    def _mmio_write(self, uc, offset, size, value, _user):
        if self.smc_bus is None:
            return
        try:
            self.smc_bus.write(offset, value, size)
        except EmulationError:
            self.mmio_errors.append(("write", offset, size, value))

    # -- hooks --------------------------------------------------------------
    def _on_code(self, uc, address, size, _user):
        if address in self.stop_at_addrs:
            self.stop_reason = "stopped_at"
            self.stop_regs = self._stop_regs(uc)
            uc.emu_stop()
            return

    def _on_cap(self, uc, _address, _size, _user):
        self._count += 1
        if self._count > self.instruction_cap:
            self.stop_reason = "capped"
            uc.emu_stop()

    def _on_invalid(self, uc, _access, address, size, value, _user):
        # The sentinel's hlt is the run's normal end, seen here only when the
        # fetch of it reports unmapped-adjacent state before the stop lands.
        if address == RETURN_SENTINEL:
            self.stop_reason = "returned"
            self.stop_regs = self._stop_regs(uc)
            return True
        raise EmulationError("unmapped access at 0x%x (%d bytes)" % (address, size))

    def stub_import(self, stub_name, addr, handler=None):
        """Register a stub slot: a bare `ret` at `addr`, calls recorded.

        When `handler` is given it is called with the Unicorn engine on entry
        (after the return address is read) and its int return becomes rax; this
        is how the scheduler binds a kernel import to its implementation.
        """
        self.uc.mem_write(addr, b"\xc3")
        self.stubs.append((addr, stub_name))
        if handler is not None:
            self.func_stubs = getattr(self, "func_stubs", {})
            self.func_stubs[addr] = handler
        return addr

    def stub_function(self, va, fn):
        """Stub an in-image function by address: when the PC reaches `va`, call
        `fn(uc)` and return to the caller with fn's returned rax (or 0).

        This replaces the OS-level boundary a function crosses (a register
        accessor whose real body talks to the bus), which is what the harness
        is for; the driver's own logic above it still executes.
        """
        self.func_stubs = getattr(self, "func_stubs", {})
        self.func_stubs[va] = fn
        return va

    def _on_stub_ret(self, uc, address, size, _user):
        fns = getattr(self, "func_stubs", None)
        if fns and address in fns:
            rsp = uc.reg_read(unicorn.x86_const.UC_X86_REG_RSP)
            ret = int.from_bytes(uc.mem_read(rsp, 8), "little")
            rax = fns[address](uc)
            uc.reg_write(unicorn.x86_const.UC_X86_REG_RSP, rsp + 8)
            uc.reg_write(unicorn.x86_const.UC_X86_REG_RAX, rax or 0)
            uc.reg_write(unicorn.x86_const.UC_X86_REG_RIP, ret)
            return
        # give every stub slot its rax = 0 answer on entry, before the ret
        if IMPORT_BASE <= address < IMPORT_BASE + 0x1000:
            uc.reg_write(unicorn.x86_const.UC_X86_REG_RAX, 0)

    def _on_code_stub(self, uc, address, size, _user):
        # A stub slot holds a bare 0xC3: the code hook records the call's
        # integer register file, then the ret returns to the caller with
        # rax = 0 (written once at bind time).
        if IMPORT_BASE <= address < IMPORT_BASE + 0x1000:
            self.calls.append(StubCall(address,
                                       uc.reg_read(unicorn.x86_const.UC_X86_REG_RCX),
                                       uc.reg_read(unicorn.x86_const.UC_X86_REG_RDX),
                                       uc.reg_read(unicorn.x86_const.UC_X86_REG_R8),
                                       uc.reg_read(unicorn.x86_const.UC_X86_REG_R9)))

    def bind_imports(self):
        """Bind the image's import table to stub slots (one bare `ret` each).

        The packed image's IAT is unbound; the kernel loader would fill it.
        Here every thunk slot gets a unique stub address in the import page,
        so a call through the IAT lands on a real `ret` and the code hook
        records the call. Returns {stub_va: "dll!name"}.
        """
        image = self.image
        pe, nsec, opt, optsz, magic = self._pe_header(image)
        dd = opt + (112 if magic == 0x20B else 96)
        imp_rva, imp_size = struct.unpack_from("<II", image, dd + 1 * 8)
        bound = {}
        if not imp_rva:
            return bound
        va = lambda r: self.base + r
        n = 0
        desc = imp_rva

        def rq(rva):
            return struct.unpack_from("<Q", self.uc.mem_read(self.base + rva, 8), 0)[0]

        def rd(rva):
            return struct.unpack_from("<I", self.uc.mem_read(self.base + rva, 4), 0)[0]

        def cstr(rva):
            out = bytearray()
            while len(out) < 128:
                b = self.uc.mem_read(self.base + rva + len(out), 1)[0]
                if b == 0:
                    break
                out.append(b)
            return bytes(out).decode("ascii", "replace")

        while imp_rva and rd(desc) != 0:
            oft_rva, _t, _f, name_rva, iat_rva = struct.unpack_from(
                "<IIIII", self.uc.mem_read(self.base + desc, 20), 0)
            if name_rva == 0 or iat_rva == 0:
                break
            dll = cstr(name_rva)
            # Read names from the ILT (OriginalFirstThunk) when present; a loaded image's IAT
            # holds resolved kernel addresses, not the name thunks the file carries.
            t = oft_rva or iat_rva
            slot = iat_rva
            while True:
                v = rq(t)
                if v == 0:
                    break
                stub_va = IMPORT_BASE + 0x20 + n * 16
                self.uc.mem_write(stub_va, b"\xc3")
                if v & (1 << 63):
                    fname = "#%d" % (v & 0xFFFF)
                else:
                    fname = cstr(v + 2)
                bound[stub_va] = "%s!%s" % (dll, fname)
                self.iat_slots[self.base + slot] = stub_va
                self.uc.mem_write(self.base + slot, struct.pack("<Q", stub_va))
                n += 1
                t += 8
                slot += 8
            desc += 20
        self._stub_names = bound
        return bound

    # -- coverage -----------------------------------------------------------
    @staticmethod
    def _parse_pdata(image, opt, optsz, magic):
        dd = opt + (112 if magic == 0x20B else 96)
        rva, sz = struct.unpack_from("<II", image, dd + 3 * 8)
        if not rva or not sz:
            return []
        e_lfanew = struct.unpack_from("<I", image, 0x3C)[0]
        nsec = struct.unpack_from("<H", image, e_lfanew + 6)[0]
        base = struct.unpack_from("<Q" if magic == 0x20B else "<I", image, opt + 24)[0]
        secs = []
        for i in range(nsec):
            o = opt + optsz + i * 40
            vsz, va, rsz, ro = struct.unpack_from("<IIII", image, o + 8)
            secs.append((va, vsz, ro, rsz))

        def r2o(r):
            for va, vsz, ro, rsz in secs:
                if va <= r < va + max(vsz, rsz):
                    return ro + (r - va)
            return None

        off = r2o(rva)
        if off is None:
            return []
        out = []
        for i in range(sz // 12):
            b, e, _u = struct.unpack_from("<III", image, off + i * 12)
            out.append((base + b, base + e))
        out.sort()
        return out

    def function_of(self, va):
        i = bisect.bisect_right(self._cov_pdata_starts, va) - 1
        if i >= 0:
            b, e = self._cov_pdata[i]
            if b <= va < e:
                return b
        return None

    def _cov_block_term(self, block):
        addr, size = block
        if addr in self._cov_terms:
            return self._cov_terms[addr]
        if self._cov_md is None:
            self._cov_md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
            self._cov_md.detail = True
        try:
            data = bytes(self.uc.mem_read(addr, size))
        except Exception:
            data = b""
        last = None
        for ins in self._cov_md.disasm(data, addr):
            last = ins
        if last is not None and last.mnemonic == "call" and last.operands:
            op = last.operands[0]
            if op.type == 2:
                # direct call: the target is the instruction's own immediate, which stays
                # the callee even when a stub intercepts it before the next block runs
                term = ("call", last.address, "direct", op.imm, last.address + last.size)
            else:
                # indirect call: resolved from the block that actually runs next; if that is
                # the return address the callee was stubbed and its target is not observable
                term = ("call", last.address, "indirect", None, last.address + last.size)
        else:
            term = (None, None, None, None, None)
        self._cov_terms[addr] = term
        return term

    def _on_block(self, uc, address, size, _user):
        self.cov_blocks.add(address)
        fn = self.function_of(address)
        if fn is not None:
            self.cov_functions.add(fn)
        if self._cov_prev is not None:
            prev = self._cov_prev
            self.cov_edges.add((prev[0], address))
            kind, site, ck, target, ret = self._cov_block_term(prev)
            if kind == "call":
                if ck == "direct":
                    self.cov_calls.add((prev[0], site, target, ck))
                elif address != ret:
                    self.cov_calls.add((prev[0], site, address, ck))
                    self.cov_indirect.add((prev[0], site, address))
        self._cov_prev = (address, size)

    def coverage_data(self):
        return {
            "blocks": sorted(self.cov_blocks),
            "functions": sorted(self.cov_functions),
            "edges": sorted(self.cov_edges),
            "calls": sorted(self.cov_calls),
            "indirect": sorted(self.cov_indirect),
        }

    def write_coverage(self, path):
        data = self.coverage_data()
        lines = []
        lines.append("# coverage image sha256 %s" % hashlib.sha256(
            self.image).hexdigest())
        for b in data["blocks"]:
            lines.append("block\t0x%x" % b)
        for f in data["functions"]:
            lines.append("function\t0x%x" % f)
        for a, b in data["edges"]:
            lines.append("edge\t0x%x\t0x%x" % (a, b))
        for frm, site, tgt, kind in data["calls"]:
            lines.append("call\t0x%x\t0x%x\t0x%x\t%s" % (frm, site, tgt, kind))
        with open(path, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        return data

    # -- the run ------------------------------------------------------------
    def call_function(self, va, rcx=None, rdx=None, r8=None, r9=None,
                      stop_at=(), instruction_cap=None):
        """Call the function at `va` with the given integer args.

        Returns a dict: reason (`returned`, `stopped_at`, `capped`), the
        observed registers at the stop, and the recorded stub calls.
        """
        self.calls = []
        self.stop_at_addrs = set(stop_at)
        self.stop_reason = None
        self.stop_regs = None
        self._count = 0
        if instruction_cap is not None:
            self.instruction_cap = instruction_cap
        uc = self.uc
        sp = self.sp
        uc.mem_write(sp - 8, struct.pack("<Q", RETURN_SENTINEL))
        uc.reg_write(unicorn.x86_const.UC_X86_REG_RSP, sp - 8)
        for reg, val in ((unicorn.x86_const.UC_X86_REG_RCX, rcx),
                         (unicorn.x86_const.UC_X86_REG_RDX, rdx),
                         (unicorn.x86_const.UC_X86_REG_R8, r8),
                         (unicorn.x86_const.UC_X86_REG_R9, r9)):
            if val is not None:
                uc.reg_write(reg, val)
        try:
            uc.emu_start(va, 0)
        except unicorn.UcError as e:
            rip = uc.reg_read(unicorn.x86_const.UC_X86_REG_RIP)
            if rip == RETURN_SENTINEL:
                self.stop_reason = "returned"
                self.stop_regs = self._stop_regs(uc)
            else:
                raise EmulationError("emulation failed at rip=0x%x: %s" % (rip, e)) from e
        if self.stop_reason is None:
            self.stop_reason = "returned"
            self.stop_regs = self._stop_regs(uc)
        return {"reason": self.stop_reason, "regs": self.stop_regs, "calls": self.calls,
                "instructions": self._count}

    def read_dword(self, va):
        return int.from_bytes(self.uc.mem_read(va, 4), "little")

    def write_bytes(self, va, data):
        self.uc.mem_write(va, bytes(data))


def read_coverage(path):
    """Read a coverage TSV written by Harness.write_coverage into its sets."""
    data = {"blocks": set(), "functions": set(), "edges": set(), "calls": set(),
            "indirect": set()}
    with open(path) as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            p = line.rstrip("\n").split("\t")
            if p[0] == "block":
                data["blocks"].add(int(p[1], 16))
            elif p[0] == "function":
                data["functions"].add(int(p[1], 16))
            elif p[0] == "edge":
                data["edges"].add((int(p[1], 16), int(p[2], 16)))
            elif p[0] == "call":
                rec = (int(p[1], 16), int(p[2], 16), int(p[3], 16), p[4])
                data["calls"].add(rec)
                if p[4] == "indirect":
                    data["indirect"].add(rec[:3])
    return data


def diff_coverage(a, b):
    """Diff two coverage files (or data dicts): what run b has that run a lacks and vice versa."""
    if isinstance(a, str):
        a = read_coverage(a)
    if isinstance(b, str):
        b = read_coverage(b)
    kinds = ("blocks", "functions", "edges", "calls", "indirect")
    out = {}
    def norm(items):
        return {tuple(x) if isinstance(x, (list, tuple)) else x for x in items}
    for k in kinds:
        sa = norm(a.get(k, ()))
        sb = norm(b.get(k, ()))
        out[k + "_added"] = sorted(sb - sa)
        out[k + "_removed"] = sorted(sa - sb)
    return out


def coverage_diff_text(diff):
    lines = []
    for k in ("blocks", "functions", "edges", "calls", "indirect"):
        for x in diff.get(k + "_added", []):
            lines.append("+%s\t%s" % (k, "\t".join("0x%x" % v if isinstance(v, int) else str(v)
                                                  for v in (x if isinstance(x, tuple) else (x,)))))
        for x in diff.get(k + "_removed", []):
            lines.append("-%s\t%s" % (k, "\t".join("0x%x" % v if isinstance(v, int) else str(v)
                                                  for v in (x if isinstance(x, tuple) else (x,)))))
    return "\n".join(lines) + ("\n" if lines else "")
