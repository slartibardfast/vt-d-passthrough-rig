#!/usr/bin/env python3
"""smc-message-map.py - the SMC message map of an ati2mtag miniport image.

The XP x64 XPDM miniport's PowerPlay layer sends SMU messages by writing a message slot and
waiting on the response slot (the register-access census names the accessors). This tool finds
every send-message routine: a function that writes a message slot S and later waits on a
response slot R that is S or S+1 (FUN_0012cb14 on 0x94/0x95, FUN_001256f0 and FUN_00129964 on
0x8b/0x8c, FUN_0011fbbc on 0x83, FUN_0012bad4 gated on the SMC-PC predicate). For each routine it
records the message/response slots, the wait primitive (mask and wanted resolved at the wait
call), the response read site and the compared response constants. The wait arm is the one the
PECI wait primitive implements: PECI_WaitOnRegister / PECI_WaitForRegisterUnequal carry both an
async arm (op 9 through the device vtable+0x168) and a spin arm (callback loop); a byte at
device+0x120 picks between them at runtime, so the image alone does not decide the arm.

For every call site (direct call or tail jump) of a send routine it resolves the message ID
(r8/edx argument) by local constant propagation with the branch-target-aware resolver of
register-census.py, matches the ID to the Hawaii PPSMC_MSG_* names from the kernel headers
(radeon ppsmc.h and amdgpu smu7_ppsmc.h, fixtures/reg-names/messages.tsv), lists the message
argument slot written before the message (slot 0xa4 SMC_MSG_ARG_0 or ix 0x80000068
SMC_SYSCON_MSG_ARG_0, with the value when it is a constant), and gives the caller chain to an
XPDM root from the xpdm map when the map reaches the caller (a direct row or a caller reached by
walking direct calls upward; otherwise it says so).

Output: work/maps/smc-messages-<image sha256 prefix>.tsv (or --out PATH), columns:
  site  sender  caller  message_id  message_name  argument  wait_arm  response_handling
  caller_chain  resolved_or_reason

Usage: smc-message-map.py --image <ati2mtag.sys> [--xpdm-map PATH] [--out PATH]
       smc-message-map.py --build-fixtures <drivers/gpu/drm tree>
"""
import argparse
import collections
import glob
import hashlib
import importlib.util
import os
import re
import sys

RIG = os.path.dirname(os.path.abspath(__file__))
FIXDIR = os.path.join(RIG, "fixtures", "reg-names")
MESSAGE_HEADERS = ("radeon/ppsmc.h", "amd/pm/powerplay/inc/smu7_ppsmc.h")
MSG_DEF = re.compile(
    r"#define\s+PPSMC_MSG_(\w+)\s+\(\(\s*(?:uint8_t|uint16_t|uint32_t)\s*\)\s*(0x[0-9A-Fa-f]+)\s*\)")
ARG_SLOTS = {"0xa4": "SMC_MSG_ARG_0", "0x80000068": "SMC_SYSCON_MSG_ARG_0"}


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(RIG, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def build_fixtures(tree):
    """Build fixtures/reg-names/messages.tsv from the two PPSMC headers."""
    os.makedirs(FIXDIR, exist_ok=True)
    rows = []
    for rel in MESSAGE_HEADERS:
        p = os.path.join(tree, rel)
        if not os.path.isfile(p):
            print("source absent: %s" % rel, file=sys.stderr)
            return 2
        with open(p) as f:
            for lineno, line in enumerate(f, 1):
                m = MSG_DEF.search(line)
                if m:
                    rows.append((int(m.group(2), 16), "PPSMC_MSG_" + m.group(1), rel, lineno))
    rows.sort(key=lambda r: (r[0], r[2], r[3]))
    with open(os.path.join(FIXDIR, "messages.tsv"), "w") as f:
        f.write("value\tname\theader\tline\n")
        for val, name, rel, lineno in rows:
            f.write("0x%x\t%s\t%s\t%d\n" % (val, name, rel, lineno))
    print("wrote fixtures/reg-names/messages.tsv (%d definitions)" % len(rows))
    return 0


class MessageNames:
    def __init__(self, fixdir=FIXDIR):
        self.names = collections.defaultdict(list)
        self.path = os.path.join(fixdir, "messages.tsv")
        with open(self.path) as f:
            f.readline()
            for line in f:
                val, name, header, lineno = line.rstrip("\n").split("\t")
                self.names[int(val, 16)].append((name, header, int(lineno)))

    def name_of(self, msg_id):
        cands = self.names.get(msg_id, [])
        if not cands:
            return "unnamed"
        distinct = sorted({c[0] for c in cands})
        if len(distinct) == 1:
            return distinct[0]
        # a value the two headers name differently: prefer the radeon name, name both
        for n, h, _l in cands:
            if h == MESSAGE_HEADERS[0]:
                return "%s (radeon) / %s" % (n, " / ".join(
                    d for d in distinct if d != n))
        return " / ".join(distinct)


class MessageMap:
    def __init__(self, image, xpdm_path=None):
        self.rc = _load("register_census", "register-census.py")
        self.image = image
        self.sha = sha256_file(image)
        self.names = self.rc.RegNames()
        self.msgnames = MessageNames()
        self.c = self.rc.Census(image, self.names)
        self.base = self.c.base
        self.rows = self.c.census()
        self.byfn = collections.defaultdict(list)
        for r in self.rows:
            self.byfn[r[1]].append(r)
        self.xpdm_path = xpdm_path
        self.xpdm_rows = collections.defaultdict(list)
        if xpdm_path and os.path.isfile(xpdm_path):
            with open(xpdm_path) as f:
                for line in f:
                    if line.startswith("#") or line.startswith("address\t"):
                        continue
                    p = line.rstrip("\n").split("\t")
                    self.xpdm_rows[p[0]].append(p)
        self._build_rev_edges()

    def _build_rev_edges(self):
        self.rev = collections.defaultdict(set)
        for b, insns in self.c.insns.items():
            for ins in insns:
                if ins.mnemonic in ("call", "jmp") and ins.operands \
                        and ins.operands[0].type == 2:
                    t = ins.operands[0].imm - self.base
                    self.rev[t].add(b)

    def _rva(self, fn_name):
        return int(fn_name.split("_")[-1], 16) - self.base

    def _raw_sites(self, targets):
        """Call/jmp (E8/E9 rel32) sites anywhere in the image that target a sender.

        The image carries many tiny tail-jump thunks outside every .pdata range; a pdata-only
        scan drops their message sends. Each candidate is accepted only when disassembling
        into it lands exactly on the instruction at the site.
        """
        pe = self.c.pe
        found = []
        for name, va, vsz, ro, rsz in pe.secs:
            data = pe.img[ro:ro + rsz]
            for i in range(len(data) - 5):
                op = data[i]
                if op not in (0xE8, 0xE9):
                    continue
                rel = int.from_bytes(data[i + 1:i + 5], "little", signed=True)
                target_rva = va + i + 5 + rel
                if target_rva not in targets:
                    continue
                site_va = self.base + va + i
                found.append((site_va, target_rva, op))
        return found

    def _thunk_context(self, site_va, target_rva):
        """Decode a pdata-less thunk ending at `site_va`: (start_va, insns, idx).

        Thunks sit on cc padding; the start is the byte after the last run of 0xCC before the
        site (or a scanned start when there is no padding).
        """
        img = self.c.pe.img
        md = self.c.md
        off = self.c.pe.rva2off(site_va - self.base)
        if off is None:
            return None

        def try_start(start):
            rva = self.c.pe.off2rva(start)
            if rva is None:
                return None
            insns = list(md.disasm(img[start:off + 8], self.base + rva))
            for idx, ins in enumerate(insns):
                if ins.address != site_va:
                    continue
                if ins.mnemonic not in ("call", "jmp") or not ins.operands \
                        or ins.operands[0].type != 2:
                    return None
                if ins.operands[0].imm - self.base != target_rva:
                    return None
                if insns[0].address + sum(len(x.bytes) for x in insns[:idx]) != site_va:
                    return None
                return (insns[0].address, insns, idx)
            return None

        lo = max(0, off - 128)
        k = off - 1
        while k >= lo and img[k] != 0xCC:
            k -= 1
        if k >= lo:
            s = k + 1
            while s < off and img[s] == 0xCC:
                s += 1
            cand = try_start(s)
            if cand:
                return cand
        best = None
        for start in range(max(0, off - 64), off + 1):
            cand = try_start(start)
            if cand is not None and (best is None or cand[0] < best[0]):
                best = cand
        return best

    def _calls_to(self, targets):
        """[(caller_fn, site_va, target_rva, msg_val, why, insns, idx)]."""
        out = []
        seen_sites = set()
        for b in self.c.starts:
            insns = self.c.insns[b]
            for i, ins in enumerate(insns):
                if ins.mnemonic in ("call", "jmp") and ins.operands \
                        and ins.operands[0].type == 2:
                    tgt = ins.operands[0].imm - self.base
                    if tgt in targets:
                        val, why = self.c._arg(insns, i, "rdx", width=2)
                        out.append((self.c.name(b), ins.address, tgt, val, why, insns, i))
                        seen_sites.add(ins.address)
        # pdata-less tail-jmp thunks (and any other direct call/jmp not inside a fragment)
        for site_va, tgt_rva, _op in self._raw_sites(targets):
            if site_va in seen_sites:
                continue
            ctx = self._thunk_context(site_va, tgt_rva)
            if ctx is None:
                out.append(("THUNK_%08x(indecodable)" % site_va, site_va, tgt_rva, None,
                            "thunk context not decodable", [], 0))
                seen_sites.add(site_va)
                continue
            start_va, insns, idx = ctx
            cp = self.rc.ConstProp(insns, self.rc.canon_reg)
            val, why = cp.value_before(idx, "rdx", width=2)
            caller = "THUNK_%08x" % start_va
            out.append((caller, site_va, tgt_rva, val, why, insns, idx))
            seen_sites.add(site_va)
        return out

    def discover_senders(self):
        """Send-message routines: write message slot S, later wait on R in {S, S+1}."""
        senders = {}
        for fn, rs in self.byfn.items():
            sw = [r for r in rs if r[2] == "slot-write" and r[6] == "resolved"
                  and 0x80 <= int(r[4], 16) < 0x100]
            waits = [r for r in rs if r[2] in ("wait-unequal", "wait-on-register")
                     and r[6] == "resolved" and 0x80 <= int(r[4], 16) < 0x100]
            for w in sw:
                s = int(w[4], 16)
                for wt in waits:
                    rr = int(wt[4], 16)
                    if rr in (s, s + 1) and int(wt[0], 16) > int(w[0], 16):
                        senders.setdefault(fn, {"message_slot": s, "response_slot": rr,
                                                "wait_site": wt[0], "wait_kind": wt[2]})
                        break
        # enrich each sender: wait call target/mask/wanted, response read, comparisons
        for fn, meta in senders.items():
            rva = int(fn.split("_")[-1], 16) - self.base
            insns = self.c.insns.get(rva, [])
            wait_va = int(meta["wait_site"], 16)
            mask = wanted = None
            wait_target = None
            for i, ins in enumerate(insns):
                if ins.address == wait_va and ins.mnemonic in ("call", "jmp") \
                        and ins.operands and ins.operands[0].type == 2:
                    wait_target = ins.operands[0].imm - self.base
                    mask, _ = self.c._arg(insns, i, "r9")
                    wanted, _ = self.c._arg(insns, i, "r8")
            meta["wait_target"] = wait_target
            meta["mask"] = mask
            meta["wanted"] = wanted
            reads = [r for r in self.byfn.get(fn, [])
                     if r[2] in ("slot-read", "wait-unequal", "wait-on-register")
                     and r[4] == "0x%x" % meta["response_slot"]]
            wait_va = int(meta["wait_site"], 16)
            read_sites = sorted(r[0] for r in self.byfn.get(fn, [])
                                if r[2] == "slot-read" and r[4] == "0x%x" % meta["response_slot"]
                                and r[6] == "resolved" and int(r[0], 16) > wait_va)
            meta["response_reads"] = read_sites
            # compared constants after the response read: cmp reg, imm and cmp reg, reg with
            # reg defined by mov reg, imm just before
            compares = []
            if read_sites:
                start_va = int(read_sites[-1], 16)
                for k, ins in enumerate(insns):
                    if ins.address < start_va:
                        continue
                    if not ins.mnemonic.startswith("cmp"):
                        continue
                    ops = ins.operands or []
                    if len(ops) != 2 or ops[0].type != 1:
                        continue
                    imm = None
                    if ops[1].type == 2:
                        imm = ops[1].imm
                    elif ops[1].type == 1:
                        r1 = self.rc.canon_reg(ins.reg_name(ops[1].reg))
                        for j in range(k - 1, max(-1, k - 5), -1):
                            pi = insns[j]
                            po = pi.operands or []
                            if pi.mnemonic == "mov" and len(po) == 2 and po[0].type == 1 \
                                    and self.rc.canon_reg(pi.reg_name(po[0].reg)) == r1 \
                                    and po[1].type == 2:
                                imm = po[1].imm
                                break
                    if imm is not None and 0 < imm < 0x100 and imm not in compares:
                        compares.append(imm)
            meta["compares"] = compares
            # wait arm from the PECI primitive: both primitives carry the runtime-selected arms
            kind = meta["wait_kind"]
            if kind == "wait-unequal":
                primitive = "PECI_WaitForRegisterUnequal"
            elif kind == "wait-on-register":
                primitive = "PECI_WaitOnRegister"
            else:
                primitive = kind
            meta["wait_arm"] = ("%s -> %s: runtime-selected arm (async op 9 via device "
                                "vtable+0x168 if byte[device+0x120]==0, else spin callback "
                                "loop); the image alone does not decide the arm" % (
                                    kind, primitive))
        return senders

    def _sender_summary(self, fn, meta):
        wt = "?" if meta.get("wait_target") is None else \
            "FUN_%08x" % (self.base + meta["wait_target"])
        mask = "-" if meta.get("mask") is None else "0x%x" % meta["mask"]
        wanted = "-" if meta.get("wanted") is None else "0x%x" % meta["wanted"]
        reads = ",".join(meta.get("response_reads") or []) or "-"
        comp = ",".join("0x%x" % v for v in meta.get("compares") or []) or "none"
        return ("sender %s message slot 0x%x response slot 0x%x wait %s at %s (%s; "
                "mask %s wanted %s) response read %s compares %s" % (
                    fn, meta["message_slot"], meta["response_slot"], meta["wait_kind"],
                    meta["wait_site"], wt, mask, wanted, reads, comp))

    def _argument(self, caller, site_va):
        """The message argument slot written in the caller before the message, if any."""
        best = None
        for r in self.byfn.get(caller, []):
            if r[2] not in ("slot-write", "write-indirect"):
                continue
            if r[4] not in ARG_SLOTS or r[6] != "resolved":
                continue
            if int(r[0], 16) < site_va:
                if best is None or int(r[0], 16) > int(best[0], 16):
                    best = r
        if best is None:
            return "-"
        rva = self._rva(caller)
        insns = self.c.insns.get(rva, [])
        val = None
        why = None
        for i, ins in enumerate(insns):
            if ins.address == int(best[0], 16):
                reg = "r8" if best[2] == "slot-write" else "r9"
                val, why = self.c._arg(insns, i, reg)
                break
        vtxt = ("<- 0x%x" % val) if val is not None else ("<- dynamic (%s)" % why if why
                                                          else "<- ?")
        return "%s %s %s" % (best[4], ARG_SLOTS[best[4]], vtxt)

    def _chain(self, caller):
        if not self.xpdm_path:
            return "no xpdm map given (caller chain not filled)"
        if not self.xpdm_rows:
            return "xpdm map is absent (%s)" % self.xpdm_path
        rva = self._rva(caller)
        seen = {rva}
        frontier = [(rva, 0, [rva])]
        while frontier:
            nxt = []
            for f, d, path in frontier:
                key = "+0x%x" % f
                if key in self.xpdm_rows:
                    row = self.xpdm_rows[key][0]
                    hops = " <- ".join("+0x%x" % x for x in path)
                    return "root %s; context %s; %s" % (row[3], row[2], hops)
                if d >= 10:
                    continue
                for p in sorted(self.rev.get(f, ())):
                    if p not in seen:
                        seen.add(p)
                        nxt.append((p, d + 1, path + [p]))
            frontier = nxt
        return "not reached by the xpdm map (no direct-call path to an XPDM root)"

    def run(self):
        senders = self.discover_senders()
        targets = {int(fn.split("_")[-1], 16) - self.base: fn for fn in senders}
        rows = []
        for caller, site, tgt, val, why, insns, idx in self._calls_to(targets):
            sender = targets[tgt]
            meta = senders[sender]
            mid = ("0x%x" % val) if val is not None else "-"
            name = self.msgnames.name_of(val) if val is not None else ""
            resolution = "resolved" if val is not None else "unresolved: %s" % why
            arg = self._argument(caller, site)
            handling = ("reads %s; wait mask %s wanted %s; compares %s" % (
                ",".join(meta.get("response_reads") or []) or "-",
                "-" if meta.get("mask") is None else "0x%x" % meta["mask"],
                "-" if meta.get("wanted") is None else "0x%x" % meta["wanted"],
                ",".join("0x%x" % v for v in meta.get("compares") or []) or "none"))
            rows.append(("0x%x" % site, sender, caller, mid, name, arg,
                         meta["wait_arm"], handling, self._chain(caller), resolution))
        rows.sort(key=lambda r: int(r[0], 16))
        return senders, rows


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--image", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--xpdm-map", default=None)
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
    sha = sha256_file(a.image)
    xpdm = a.xpdm_map or os.path.join(RIG, "work", "maps", "xpdm-%s.tsv" % sha[:8])
    mm = MessageMap(a.image, xpdm if os.path.isfile(xpdm) else None)
    senders, rows = mm.run()
    out = a.out or os.path.join(RIG, "work", "maps", "smc-messages-%s.tsv" % sha[:8])
    lines = ["# smc-message-map image %s sha256 %s base 0x%x" % (
        os.path.basename(a.image), sha, mm.base)]
    for fn in ("names.tsv", "slots.tsv", "sources.tsv", "messages.tsv"):
        p = os.path.join(FIXDIR, fn)
        if os.path.isfile(p):
            lines.append("# table fixtures/reg-names/%s sha256 %s" % (fn, sha256_file(p)))
    if mm.xpdm_path:
        lines.append("# xpdm-map %s sha256 %s" % (mm.xpdm_path, sha256_file(mm.xpdm_path)))
    else:
        lines.append("# xpdm-map: absent; caller_chain column states so")
    for fn in sorted(senders, key=lambda f: int(f.split("_")[-1], 16)):
        lines.append("# " + mm._sender_summary(fn, senders[fn]))
    lines.append("site\tsender\tcaller\tmessage_id\tmessage_name\targument\twait_arm\t"
                 "response_handling\tcaller_chain\tresolved_or_reason")
    for r in rows:
        lines.append("\t".join(r))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, out)
    print("wrote %s (%d senders, %d call sites)" % (out, len(senders), len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
