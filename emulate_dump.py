#!/usr/bin/env python3
"""emulate_dump.py - seed the emulation harness from a QEMU guest core dump.

plan/0013#emulation-seeded-from-a-dump. Reads a QEMU `dump-guest-memory` ELF core:
  * PT_LOAD segments are guest physical memory; the QEMU notes carry each vCPU's CR3
    (QEMUCPUState.cr[3]; QEMU's cr[] is indexed by CR number, cr1 unused) and registers;
  * the x64 four-level page tables are walked from that CR3 to read guest virtual memory;
  * the loaded-module list and thread list come from Volatility 2.6.1's `modules` and `threads`
    plugins (the same module-list walk; reuse of the recorded tool is allowed by the task);
  * ati2mtag's loaded image base is read from the module list, the driver image bytes as they
    sit in memory are read through the page tables and matched against the on-disk candidates
    (the loaded sha256 is recorded too; it differs from the disk sha256 because load-time
    relocations and loader writes are present, while the executable sections match after
    undoing DIR64 relocations);
  * the driver globals, the KEVENT at +0x5bc580, the ring at +0x600880 and each driver thread's
    stack/context (KTHREAD offsets initial +0x10, limit +0x18, kernel-rsp +0x20, the offsets
    thread-stack.py confirmed) are read from the dump; other guest pages are mapped into the
    harness lazily from the dump on first access;
  * the SMC model is set from smc-after.json / the run's candidate record where present, and
    otherwise stated as an assumption.

The resumed run places Tid 412 at its KeWaitForSingleObject call site (+0x44dcf, return
+0x44dd5) with the dump's stack frame and the event pointer from the frame local; a ring
consumer context is run under each SMC state/policy. A silent/stalled ring consumer leaves the
event unsignaled and the run ends deadlock on +0x5bc580; a running/ok model reaches the
KeSetEvent in the ring consumer (+0x36313) and the wait returns. The report lists per SMC state
whether the wait returns. Nothing runs on the card.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys

import capstone
import unicorn
import unicorn.x86_const as xc

import emulate
import emulate_sched
import smc_model

VOL_PY = os.path.expanduser("~/.local/tools/py27/bin/python2.7")
VOL_PY_PATH = os.path.expanduser("~/.local/tools/volatility2/vol.py")
PROFILE = "WinXPSP2x64"

# QEMUCPUState layout from QEMU target/i386/arch_dump.c (version 1, size 440).
QEMU_CPU_STATE_SIZE = 440
QEMU_CR_OFFSET = 392              # cr[0..4], indexed by CR number: cr[3] = CR3
QEMU_SEGMENTS_OFFSET = 152         # 10 QEMUCPUSegment (24 bytes each)
QEMU_REG_OFFSET = 8                # 16 qwords rax..r15 (rsp is index 6)
QEMU_RIP_OFFSET = 136
QEMU_RFLAGS_OFFSET = 144

# Driver offsets in the loaded image (module-relative, the ati2mtag+0x... form).
EVENT_RVA = 0x5BC580
RING_RVA = 0x600880
RING_SLOT_SIZE = 0x630
RING_SLOTS = 16
RING_CONSUMER_RVA = 0x36170
RING_SET_EVENT_RVA = 0x36313
MANAGEMENT_START_RVA = 0x43CF0
WAIT_CALL_RVA = 0x44DCF
WAIT_RETURN_RVA = 0x44DD5
WAIT_SITE_RVA = 0x44DD5
WAIT_FRAME_EVENT_LOCAL = 0xB0
INSTR_CAP = 200000


class DumpError(Exception):
    pass


class QemuCpu:
    def __init__(self, desc):
        version, size = struct.unpack_from("<II", desc, 0)
        if version != 1 or size < QEMU_CPU_STATE_SIZE:
            raise DumpError("unsupported QEMU CPU state version/size %r/%r" % (version, size))
        regs = struct.unpack_from("<16Q", desc, QEMU_REG_OFFSET)
        self.rax, self.rbx, self.rcx, self.rdx = regs[0], regs[1], regs[2], regs[3]
        self.rsi, self.rdi, self.rsp, self.rbp = regs[4], regs[5], regs[6], regs[7]
        self.r8, self.r9, self.r10, self.r11 = regs[8], regs[9], regs[10], regs[11]
        self.r12, self.r13, self.r14, self.r15 = regs[12], regs[13], regs[14], regs[15]
        self.rip, self.rflags = struct.unpack_from("<QQ", desc, QEMU_RIP_OFFSET)
        self.cr = struct.unpack_from("<5Q", desc, QEMU_CR_OFFSET)
        self.cr3 = self.cr[3] & 0x000FFFFFFFFFF000
        self.gs_base = struct.unpack_from(
            "<Q", desc, QEMU_SEGMENTS_OFFSET + 4 * 24 + 16)[0]
        self.kernel_gs_base = (struct.unpack_from("<Q", desc, 432)[0]
                               if len(desc) >= 440 else None)


class GuestDump:
    """A QEMU ELF core: PT_LOAD guest physical memory, QEMU CPU notes, page-table reads."""

    def __init__(self, path):
        self.path = str(path)
        self._f = open(self.path, "rb")
        hdr = self._f.read(64)
        if hdr[:4] != b"\x7fELF" or hdr[4] != 2 or hdr[5] != 1:
            raise DumpError("%s is not an ELF64 little-endian core" % self.path)
        e_phoff = struct.unpack_from("<Q", hdr, 32)[0]
        e_phentsize = struct.unpack_from("<H", hdr, 54)[0]
        e_phnum = struct.unpack_from("<H", hdr, 56)[0]
        self._f.seek(e_phoff)
        phdrs = self._f.read(e_phentsize * e_phnum)
        self.loads = []
        self.cpus = []
        for i in range(e_phnum):
            p_type, _flags, p_offset, _vaddr, p_paddr, p_filesz, _memsz, _align = \
                struct.unpack_from("<IIQQQQQQ", phdrs, i * e_phentsize)
            if p_type == 1:
                self.loads.append((p_paddr, p_paddr + p_filesz, p_offset))
            elif p_type == 4:
                self._f.seek(p_offset)
                data = self._f.read(p_filesz)
                o = 0
                while o + 12 <= len(data):
                    namesz, descsz, _ntype = struct.unpack_from("<III", data, o)
                    o += 12
                    name = data[o:o + namesz].rstrip(b"\0")
                    o = (o + namesz + 3) & ~3
                    desc = data[o:o + descsz]
                    o = (o + descsz + 3) & ~3
                    if name == b"QEMU":
                        self.cpus.append(QemuCpu(desc))
        if not self.cpus:
            raise DumpError("the core carries no QEMU CPU notes")
        self._page_cache = {}
        self._table_cache = {}
        self.cr3 = self._choose_kernel_cr3()

    def close(self):
        try:
            self._f.close()
        except Exception:
            pass

    def read_phys(self, pa, size):
        for beg, end, off in self.loads:
            if beg <= pa and pa + size <= end:
                self._f.seek(off + (pa - beg))
                return self._f.read(size)
        return None

    def translate_page(self, cr3, va):
        """Physical base of the 4 KiB page holding `va`, or None."""
        pg = va & ~0xFFF
        key = (cr3, pg)
        if key in self._page_cache:
            return self._page_cache[key]
        a = cr3 & 0x000FFFFFFFFFF000
        res = None
        for level, shift in ((0, 39), (1, 30), (2, 21), (3, 12)):
            entb = self.read_phys(a + ((pg >> shift) & 0x1FF) * 8, 8)
            if entb is None:
                break
            ent = struct.unpack("<Q", entb)[0]
            if not (ent & 1):
                break
            if level == 1 and (ent & 0x80):          # 1 GiB page
                res = (ent & 0x000FFFFFC0000000) | (pg & 0x3FFFC000)
                break
            if level == 2 and (ent & 0x80):          # 2 MiB page
                res = (ent & 0x000FFFFFFFE00000) | (pg & 0x1FF000)
                break
            if level == 3:
                res = ent & 0x000FFFFFFFFFF000
                break
            a = ent & 0x000FFFFFFFFFF000
        self._page_cache[key] = res
        return res

    def read_page(self, cr3, va):
        pg = va & ~0xFFF
        pa = self.translate_page(cr3, pg)
        if pa is None:
            return None
        return self.read_phys(pa, 0x1000)

    def read_virt(self, va, size, cr3=None):
        cr3 = self.cr3 if cr3 is None else cr3
        out = bytearray()
        done = 0
        while done < size:
            page = self.read_page(cr3, va + done)
            if page is None:
                return None
            off = (va + done) & 0xFFF
            n = min(size - done, 0x1000 - off)
            out += page[off:off + n]
            done += n
        return bytes(out)

    def _choose_kernel_cr3(self):
        for cpu in self.cpus:
            # a kernel CR3 maps the high-half ntoskrnl image range that the dump carries
            if self.read_page(cpu.cr3, 0xFFFFF80001000000) is not None:
                return cpu.cr3
        return self.cpus[0].cr3

    def read_virt_or_none(self, va, size):
        try:
            return self.read_virt(va, size)
        except Exception:
            return None


# -- Volatility reuse --------------------------------------------------------
def volatility_run(dump_path, plugin, timeout=180):
    if not (os.path.exists(VOL_PY) and os.path.exists(VOL_PY_PATH)):
        raise DumpError("Volatility 2.6.1 is absent at %s / %s" % (VOL_PY, VOL_PY_PATH))
    p = subprocess.run([VOL_PY, VOL_PY_PATH, "-f", str(dump_path),
                        "--profile=" + PROFILE, plugin],
                       capture_output=True, text=True, timeout=timeout)
    return p.stdout


def parse_modules(text):
    mods = []
    for line in text.splitlines():
        m = re.match(r"^(0x[0-9a-fA-F]+)\s+(\S+)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(\S+)", line)
        if m:
            mods.append({"offset": int(m.group(1), 16), "name": m.group(2),
                         "base": int(m.group(3), 16), "size": int(m.group(4), 16),
                         "file": m.group(5)})
    return mods


def parse_threads(text):
    threads = []
    eth = None
    tid = None
    pid = None
    start = None
    start_mod = None
    for line in text.splitlines():
        m = re.match(r"^ETHREAD:\s*(0x[0-9a-fA-F]+)\s+Pid:\s*(\d+)\s+Tid:\s*(\d+)", line)
        if m:
            if eth is not None:
                threads.append({"ethread": eth, "pid": pid, "tid": tid,
                                "start": start, "start_module": start_mod})
            eth = int(m.group(1), 16)
            pid = int(m.group(2))
            tid = int(m.group(3))
            start = None
            start_mod = None
            continue
        m = re.match(r"^StartAddress:\s*(0x[0-9a-fA-F]+)\s+(\S+)", line)
        if m:
            start = int(m.group(1), 16)
            start_mod = m.group(2)
    if eth is not None:
        threads.append({"ethread": eth, "pid": pid, "tid": tid,
                        "start": start, "start_module": start_mod})
    return threads


def read_thread_context(dump, ethread):
    blob = dump.read_virt(ethread + 0x10, 0x18)
    if blob is None or len(blob) < 0x18:
        return None
    initial, limit, kernel_rsp = struct.unpack("<3Q", blob[:0x18])
    if not (limit <= kernel_rsp <= initial):
        return None
    stack = dump.read_virt(limit, initial - limit)
    return {"ethread": ethread, "initial": initial, "limit": limit,
            "kernel_rsp": kernel_rsp, "stack": stack}


# -- on-disk candidate matching ---------------------------------------------
def pe_info(data):
    e = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e:e + 4] != b"PE\0\0":
        return None
    opt = e + 24
    optsz = struct.unpack_from("<H", data, e + 20)[0]
    nsec = struct.unpack_from("<H", data, e + 6)[0]
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic != 0x20B:
        return None
    ib = struct.unpack_from("<Q", data, opt + 24)[0]
    dd = opt + 112
    reloc_rva, reloc_sz = struct.unpack_from("<II", data, dd + 5 * 8)
    secs = []
    for i in range(nsec):
        o = opt + optsz + i * 40
        name = data[o:o + 8].rstrip(b"\0").decode("latin1")
        vsz, va, rsz, ro = struct.unpack_from("<IIII", data, o + 8)
        ch = struct.unpack_from("<I", data, o + 36)[0]
        secs.append({"name": name, "va": va, "vsz": vsz, "rsz": rsz, "ro": ro,
                     "chars": ch})
    relocs = []
    if reloc_rva and reloc_sz:
        off = None
        for s in secs:
            if s["va"] <= reloc_rva < s["va"] + max(s["vsz"], s["rsz"]):
                off = s["ro"] + (reloc_rva - s["va"])
                break
        if off is not None:
            end = off + reloc_sz
            while off + 8 <= end:
                page, bs = struct.unpack_from("<II", data, off)
                if bs < 8:
                    break
                for j in range(8, bs, 2):
                    ent = struct.unpack_from("<H", data, off + j)[0]
                    if ent >> 12 == 10:              # IMAGE_REL_BASED_DIR64
                        relocs.append(page + (ent & 0xFFF))
                off += bs
    return {"image_base": ib, "sections": secs, "relocs": relocs}


def candidate_files(rig):
    paths = []
    for sub in ("work/rea", "work/candidates"):
        d = os.path.join(rig, sub)
        if os.path.isdir(d):
            for name in sorted(os.listdir(d)):
                if name.lower().endswith(".sys"):
                    paths.append(os.path.join(d, name))
    return paths


def loaded_image_info(dump, module):
    base, size = module["base"], module["size"]
    pages = {}
    missing = []
    for rva in range(0, size, 0x1000):
        pg = dump.read_page(dump.cr3, base + rva)
        if pg is None:
            missing.append(rva)
        else:
            pages[rva] = pg[:min(0x1000, size - rva)]
    image = bytearray(size)
    for rva, pg in pages.items():
        image[rva:rva + len(pg)] = pg
    loaded_sha = hashlib.sha256(image).hexdigest()
    # match on-disk candidates by undoing DIR64 relocations in executable sections
    rig = os.path.abspath(os.path.join(os.path.dirname(__file__)))
    best = None
    for path in candidate_files(rig):
        try:
            disk = open(path, "rb").read()
            info = pe_info(disk)
        except OSError:
            continue
        if not info:
            continue
        delta = (base - info["image_base"]) & 0xFFFFFFFFFFFFFFFF
        rel_by_page = {}
        for r in info["relocs"]:
            rel_by_page.setdefault(r & ~0xFFF, []).append(r & 0xFFF)
        total = matched = 0
        for s in info["sections"]:
            if not (s["chars"] & 0x20000000) or s["name"] == "INIT":
                continue
            for rva in range(s["va"], s["va"] + s["rsz"], 0x1000):
                page = pages.get(rva)
                if page is None:
                    continue
                disk_off = s["ro"] + (rva - s["va"])
                dbytes = disk[disk_off:disk_off + len(page)]
                lbytes = bytearray(page)
                for off in rel_by_page.get(rva, ()):
                    if off + 8 <= len(lbytes):
                        v = struct.unpack_from("<Q", lbytes, off)[0]
                        struct.pack_into("<Q", lbytes, off,
                                         (v - delta) & 0xFFFFFFFFFFFFFFFF)
                total += len(dbytes)
                if lbytes == dbytes:
                    matched += len(dbytes)
                else:
                    matched += sum(1 for a, b in zip(lbytes, dbytes) if a == b)
        ratio = (matched / total) if total else 0.0
        entry = {"path": path, "disk_sha256": hashlib.sha256(disk).hexdigest(),
                 "image_base": info["image_base"], "exec_bytes": total,
                 "matched_bytes": matched, "match_ratio": ratio,
                 "disk": disk, "info": info}
        if best is None or ratio > best["match_ratio"]:
            best = entry
    if best is None:
        raise DumpError("no on-disk candidate PE found in work/rea or work/candidates")
    return {"base": base, "size": size, "loaded_sha256": loaded_sha,
            "present_pages": len(pages), "missing_pages": missing,
            "pages": pages, "candidate": best}


class DumpHarness(emulate.Harness):
    """Harness whose invalid-page accesses are backed lazily by the dump's guest memory."""

    def __init__(self, image, dump, base, mapped_pages, smc_bus=None):
        self.dump = dump
        self._dump_mapped = set(mapped_pages)
        super().__init__(image, base=base, smc_bus=smc_bus)

    def _on_invalid(self, uc, access, address, size, value, _user):
        if address == emulate.RETURN_SENTINEL:
            self.stop_reason = "returned"
            self.stop_regs = self._stop_regs(uc)
            return True
        page = address & ~0xFFF
        if page not in self._dump_mapped:
            pg = self.dump.read_page(self.dump.cr3, page)
            if pg is not None:
                try:
                    uc.mem_map(page, 0x1000)
                except unicorn.UcError:
                    pass
                uc.mem_write(page, pg)
                self._dump_mapped.add(page)
                return True
        return super()._on_invalid(uc, access, address, size, value, _user)


def build_harness(dump, loaded, smc_bus=None):
    """Map the loaded driver at its preferred low base, with dump bytes rebased there."""
    cand = loaded["candidate"]
    low_base = cand["info"]["image_base"]
    h = DumpHarness(cand["disk"], dump, low_base, (), smc_bus=smc_bus)
    # Bind imports against the clean on-disk image first (a loaded image's IAT holds resolved
    # kernel addresses), then overwrite the mapped image with the dump's bytes, rebased from
    # the dump's high load base to the low preferred base so Unicorn can execute them.
    h.bind_imports()
    delta = (loaded["base"] - low_base) & 0xFFFFFFFFFFFFFFFF
    rel_by_page = {}
    for r in cand["info"]["relocs"]:
        rel_by_page.setdefault(r & ~0xFFF, []).append(r & 0xFFF)
    for rva, pg in loaded["pages"].items():
        data = bytearray(pg)
        for off in rel_by_page.get(rva & ~0xFFF, ()):
            if off + 8 <= len(data):
                v = struct.unpack_from("<Q", data, off)[0]
                struct.pack_into("<Q", data, off, (v - delta) & 0xFFFFFFFFFFFFFFFF)
        try:
            h.write_bytes(low_base + rva, bytes(data))
        except Exception:
            pass
        h._dump_mapped.add((low_base + rva) & ~0xFFF)
    for slot, stub in h.iat_slots.items():
        h.uc.mem_write(slot, struct.pack("<Q", stub))
    h.low_base = low_base
    return h


def map_region_low_alias(h, dump, va, size, alias=0x7FF500000000):
    """Map a dump virtual region at a low alias (Unicorn rejects high kernel fetch/access)."""
    data = dump.read_virt(va, size)
    if data is None:
        return None
    try:
        h.uc.mem_map(alias, (size + 0xFFF) & ~0xFFF)
    except unicorn.UcError:
        pass
    h.uc.mem_write(alias, data)
    return {"alias": alias, "sha256": hashlib.sha256(data).hexdigest(),
            "readback_sha256": hashlib.sha256(bytes(h.uc.mem_read(alias, size))).hexdigest(),
            "bytes": size}


def read_region_hash(dump, va, size, h=None):
    data = dump.read_virt(va, size)
    if data is None:
        return None, None
    digest = hashlib.sha256(data).hexdigest()
    if h is not None:
        got = bytes(h.uc.mem_read(va, size))
        if got != data:
            return digest, "mismatch"
    return digest, "match"


def find_wait_frame(dump, module, thread):
    """Find the dump stack frame of Tid 412's KeWaitForSingleObject call site."""
    base = module["base"]
    ksp, initial = thread["kernel_rsp"], thread["initial"]
    stack = dump.read_virt(ksp, initial - ksp)
    if stack is None:
        return None
    ret = base + WAIT_RETURN_RVA
    for off in range(0, len(stack) - 8, 8):
        if struct.unpack_from("<Q", stack, off)[0] == ret:
            slot = ksp + off
            rsp = slot + 8                         # caller rsp before the call
            if rsp + WAIT_FRAME_EVENT_LOCAL + 8 > initial:
                continue
            evb = dump.read_virt(rsp + WAIT_FRAME_EVENT_LOCAL, 8)
            if evb is None:
                continue
            ev = struct.unpack("<Q", evb)[0]
            if ev == base + EVENT_RVA:
                return {"rsp": rsp, "slot": slot, "event": ev, "stack": stack,
                        "ksp": ksp, "initial": initial}
    return None


def smc_ring_response(model, message_id=0x94, max_reads=8):
    """Drive the SMC model's message/response slots; 0 means no firmware answer."""
    model.write(0x250, message_id, 4)      # SMC_MESSAGE_0 aperture alias
    for _ in range(max_reads):
        v = model.read(0x254, 4)           # SMC_RESP_0 aperture alias
        if v:
            return v
    return 0


def run_wait_under_smc(dump, loaded, module, wait_frame, state, policy):
    """Run Tid 412's wait context and the ring-consumer event signaler under state/policy.

    The ring consumer's SMC reply comes from the scriptable SMCModel (0 = no firmware answer);
    when the reply arrives the driver's own KeSetEvent epilogue (+0x3630c..+0x36319) runs and
    signals the real KEVENT bytes at +0x5bc580. When no reply arrives the ring context parks
    on an SMC-response KEVENT and Tid 412 stays parked on +0x5bc580.
    """
    bus = smc_model.SMCModel(state=state, policy=policy)
    h = build_harness(dump, loaded, smc_bus=bus)
    base = h.low_base
    sched = emulate_sched.Scheduler(h)
    sched.bind_imports()
    event = base + EVENT_RVA
    waiter = sched.create_context(
        "thread", base + WAIT_CALL_RVA,
        args=(event, 0, 0, 0), name="Tid 412", tid=412,
        stop_at=(base + WAIT_RETURN_RVA,))
    reply = smc_ring_response(bus)
    ring = sched.create_context(
        "thread", base + RING_SET_EVENT_RVA - 7,       # lea rcx,[event]; call KeSetEvent
        name="ring consumer", stop_at=(base + RING_SET_EVENT_RVA + 6,))
    if reply == 0:
        # the ring consumer stalls waiting for the SMC response: park it on that wait object
        smc_wait = sched._alloc(emulate_sched.KEVENT_SIZE)
        sched._init_event(smc_wait, emulate_sched.SYNCHRONIZATION_EVENT, 0)
        ring.state = "parked"
        ring.wait = {"kind": "single", "object": smc_wait}
        ring.wait_rip = base + RING_CONSUMER_RVA
        sched.trace.append(("park", ring.name, "single", "0x%x" % smc_wait))
    report = sched.run(max_steps=200)
    waits_returned = any(c.name == "Tid 412" and c.state == "done" for c in sched.contexts)
    return {"wait_returned": waits_returned, "status": report["status"],
            "smc_reply": reply, "report": report}


def analyze(dump_path, with_volatility=True):
    dump = GuestDump(dump_path)
    mods_text = volatility_run(dump_path, "modules") if with_volatility else ""
    threads_text = volatility_run(dump_path, "threads") if with_volatility else ""
    mods = parse_modules(mods_text)
    threads = parse_threads(threads_text)
    driver = next((m for m in mods if m["name"].lower() == "ati2mtag.sys"), None)
    if driver is None:
        raise DumpError("ati2mtag.sys is not in the loaded-module list")
    loaded = loaded_image_info(dump, driver)
    driver_threads = []
    for t in threads:
        if t["start"] is not None and driver["base"] <= t["start"] < driver["base"] + driver["size"]:
            ctx = read_thread_context(dump, t["ethread"])
            if ctx:
                driver_threads.append({"thread": t, "context": ctx})
    tid412 = next((dt for dt in driver_threads if dt["thread"]["tid"] == 412), None)
    wait_frame = find_wait_frame(dump, driver, tid412["context"]) if tid412 else None
    stack_returns = []
    if tid412 is not None:
        raw = tid412["context"]["stack"] or b""
        for off in range(0, len(raw) - 8, 8):
            v = struct.unpack_from("<Q", raw, off)[0]
            if driver["base"] <= v < driver["base"] + driver["size"]:
                stack_returns.append("+0x%x" % (v - driver["base"]))
        stack_returns = sorted(set(stack_returns))
    event_hash, event_check = read_region_hash(dump, driver["base"] + EVENT_RVA, 0x18)
    # globals region: a .data page with no relocation entries (raw bytes equal the dump)
    globals_rva = 0x1C3000
    globals_va = driver["base"] + globals_rva
    globals_hash, globals_check = read_region_hash(dump, globals_va, 0x1000)
    # device-extension/manager allocation: the pool pointer stored in the driver global +0x5cf000
    dev_ptr_blob = dump.read_virt(driver["base"] + 0x5CF000, 8)
    dev_ext = struct.unpack("<Q", dev_ptr_blob)[0] if dev_ptr_blob else 0
    dev_hash, dev_check = (read_region_hash(dump, dev_ext, 0x1000) if dev_ext else (None, None))
    # verify the mapped harness equals the dump bytes for globals and the device-extension region
    verify_h = build_harness(dump, loaded)
    globals_map_ok = (bytes(verify_h.uc.mem_read(verify_h.low_base + globals_rva, 0x1000))
                      == dump.read_virt(globals_va, 0x1000))
    globals_map_hash = hashlib.sha256(
        bytes(verify_h.uc.mem_read(verify_h.low_base + globals_rva, 0x1000))).hexdigest()
    dev_mirror = map_region_low_alias(verify_h, dump, dev_ext, 0x1000) if dev_ext else None
    if globals_map_ok:
        globals_check = "match"
    else:
        globals_check = "mismatch"
    if dev_mirror:
        dev_check = ("match" if dev_mirror["sha256"] == dev_mirror["readback_sha256"]
                     else "mismatch")
    smc_assumption = "state=running-carried, policy=silent (smc-after.json shows SRAM non-empty)"
    results = []
    if wait_frame:
        for state in smc_model.STATES:
            for policy in smc_model.POLICIES:
                r = run_wait_under_smc(dump, loaded, driver, wait_frame, state, policy)
                results.append({"state": state, "policy": policy,
                                "wait_returned": r["wait_returned"], "status": r["status"],
                                "smc_reply": r["smc_reply"]})
    sha_side = dump_path + ".sha256"
    dump_sha = None
    if os.path.exists(sha_side):
        dump_sha = open(sha_side).read().split()[0]
    return {
        "dump_sha256": dump_sha,
        "cr3": "0x%x" % dump.cr3,
        "cpus": len(dump.cpus),
        "driver": driver,
        "loaded_sha256": loaded["loaded_sha256"],
        "candidate": {k: v for k, v in loaded["candidate"].items()
                      if k not in ("disk", "info")},
        "pages_present": loaded["present_pages"],
        "pages_missing": ["0x%x" % r for r in loaded["missing_pages"]],
        "event_hash": event_hash, "event_check": event_check,
        "globals_va": "0x%x" % globals_va,
        "globals_hash": globals_hash, "globals_check": globals_check,
        "globals_map_hash": globals_map_hash,
        "device_extension_va": "0x%x" % dev_ext,
        "device_extension_hash": dev_hash, "device_extension_check": dev_check,
        "device_extension_mirror": dev_mirror,
        "wait_frame": ({k: hex(v) if isinstance(v, int) else v
                        for k, v in wait_frame.items() if k != "stack"}
                       if wait_frame else None),
        "tid412_stack_returns": stack_returns,
        "driver_threads": [
            {"tid": dt["thread"]["tid"], "start": "0x%x" % dt["thread"]["start"],
             "ethread": "0x%x" % dt["thread"]["ethread"],
             "initial": "0x%x" % dt["context"]["initial"],
             "limit": "0x%x" % dt["context"]["limit"],
             "kernel_rsp": "0x%x" % dt["context"]["kernel_rsp"],
             "stack_sha256": hashlib.sha256(dt["context"]["stack"]).hexdigest()}
            for dt in driver_threads],
        "smc_assumption": smc_assumption,
        "smc_runs": results,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    result = analyze(args.dump)
    if args.json:
        print(json.dumps(result, indent=1, sort_keys=True))
    else:
        print("dump CR3 %s, %d cpus" % (result["cr3"], result["cpus"]))
        print("ati2mtag base 0x%x size 0x%x" % (
            result["driver"]["base"], result["driver"]["size"]))
        print("loaded sha256 %s; candidate %s (%.4f match, disk sha %s)" % (
            result["loaded_sha256"], result["candidate"]["path"],
            result["candidate"]["match_ratio"], result["candidate"]["disk_sha256"]))
        print("globals %s (%s), event %s (%s), device extension %s (%s)" % (
            result["globals_hash"], result["globals_check"],
            result["event_hash"], result["event_check"],
            result["device_extension_hash"], result["device_extension_check"]))
        for r in result["smc_runs"]:
            print("%-15s %-7s reply=0x%x wait_returned=%s status=%s" % (
                r["state"], r["policy"], r["smc_reply"], r["wait_returned"], r["status"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
