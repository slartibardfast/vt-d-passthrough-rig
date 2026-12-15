#!/usr/bin/env python3
"""powertune_stub.py - the Hawaii case our powertune select lacks, as bytes.

`PhwCIslands_InitializePowerTuneDefaults` (`VA 0x12A73C`) switches on `DID - 0x6640`; no Hawaii DID
is in the chain, so our own `0x67B0` falls to the Bonaire table and raises `[209]`. The case is an
inserted stub, because the chain has no spare slot and the function's prologue has no 5-byte
instruction boundary.

The slot used is the `sub eax, 0x6640` at `VA 0x12A74F` - exactly five bytes, replaced by a far
`jmp`. At that point EAX already holds the DID, so the stub compares EAX directly; for a DID that is
not Hawaii it performs the displaced subtraction and jumps to `0x12A754`, the original chain's head.
For a Hawaii DID it stores the table at `[priv+0x15c8]` and jumps to `0x12A7E3`, the label after the
select. RDX is saved and restored across the store: it is the function's second argument, which the
original has not used yet and may need later. RBX is set to RCX at the stub's entry, as the chain's
own head does at `0x12A754`, because the after-select code uses RBX as the hwmgr.

Tables: radeon's `struct ci_pt_defaults` (ci_dpm.c), the oracle for the XP port - six u8, two bytes
of alignment, two u32, then two arrays of fifteen u16, padded to the 0x50 stride the Win7 tables use.
The 0x67B9/0x67BE pair keeps the table our driver already has, as the Win7 map does.
"""
import struct

SLOT_FILE = 0x119D4F           # VA 0x12A74F: `sub eax,0x6640`
ORIG_RESUME = 0x12A754         # the original chain head, after the displaced instruction
AFTER_SELECT = 0x12A7E3        # the label after the select stores its pointer
EXISTING_BONAIRE_TABLE = 0x32BA20
CI_BASE = 0x6640

HAWAII_XT = {"did": (0x67B0, 0x67B8),
             "fields": (1, 0x0F, 0xFD, 0x19, 5, 0x14), "display_cac": 0,
             "bapm_temp_gradient": 0xB0000,
             "r": (0x2E, 0x00, 0x00, 0x88, 0x00, 0x00, 0x72, 0x60, 0x51, 0xA7, 0x79, 0x6B, 0x90,
                   0xBD, 0x79),
             "rc": (0x217, 0x217, 0x217, 0x242, 0x242, 0x242, 0x269, 0x269, 0x269, 0x2A1, 0x2A1,
                    0x2A1, 0x2C9, 0x2C9, 0x2C9)}
HAWAII_PRO = {"did": (0x67B1, 0x67BA),
              "fields": (1, 0x0F, 0xFD, 0x19, 5, 0x14), "display_cac": 0,
              "bapm_temp_gradient": 0x65062,
              "r": (0x2E, 0x00, 0x00, 0x88, 0x00, 0x00, 0x72, 0x60, 0x51, 0xA7, 0x79, 0x6B, 0x90,
                    0xBD, 0x79),
              "rc": (0x217, 0x217, 0x217, 0x242, 0x242, 0x242, 0x269, 0x269, 0x269, 0x2A1, 0x2A1,
                     0x2A1, 0x2C9, 0x2C9, 0x2C9)}
BONAIRE_DID = (0x67B9, 0x67BE)


def table_bytes(t):
    b = bytes(t["fields"]) + b"\x00\x00"
    b += struct.pack("<II", t["display_cac"], t["bapm_temp_gradient"])
    b += struct.pack("<15H", *t["r"]) + struct.pack("<15H", *t["rc"])
    return b + b"\x00" * (0x50 - len(b))


def _store_and_jump(code, after):
    """mov rdx,[rcx+0x48] ; mov [rdx+0x15c8],rax ; jmp after  (RDX is caller-saved here)."""
    code += b"\x52"                                       # push rdx (preserve the 2nd argument)
    code += b"\x48\x8b\x51\x48"                           # mov rdx,[rcx+0x48]
    code += b"\x48\x89\x82\xc8\x15\x00\x00"               # mov [rdx+0x15c8],rax
    code += b"\x5a"                                       # pop rdx
    pos = len(code)
    code += b"\xe9\x00\x00\x00\x00"                       # jmp after
    return pos


def build(base_va, resume=ORIG_RESUME, after=AFTER_SELECT):
    """Assemble the stub for a section whose first byte lands at `base_va`."""
    code = bytearray()
    fix = []                                              # (offset, kind, target)

    # The chain's own head does `mov rbx, rcx` at 0x12A754 before switching; every match path
    # jumps over the chain to the after label, where the code uses RBX as the hwmgr
    # (`btrl $0xc,0x1f0(%rbx)` ...). Measured 2026-12-15: without this the card faulted with
    # 0xc0000005 at ati2mtag+0x11a7e3.
    code.extend(b"\x48\x8b\xd9")                          # mov rbx, rcx

    def cmp_je(did, label):
        code.extend(b"\x3d" + struct.pack("<I", did))     # cmp eax, imm32  (EAX = DID)
        pos = len(code)
        code.extend(b"\x74\x00")                          # je rel8
        fix.append((pos + 1, "rel8", label))

    for did in HAWAII_XT["did"]:
        cmp_je(did, "xt")
    for did in HAWAII_PRO["did"]:
        cmp_je(did, "pro")
    for did in BONAIRE_DID:
        cmp_je(did, "bon")
    code.extend(b"\x2d" + struct.pack("<I", CI_BASE))     # sub eax,0x6640 (the displaced op)
    pos = len(code)
    code.extend(b"\xe9\x00\x00\x00\x00")                  # jmp resume
    fix.append((pos + 1, "rel32", resume))

    blocks = {}
    tables_va = {}

    def lea_table(name, table):
        blocks[name] = len(code)
        pos = len(code)
        code.extend(b"\x48\x8d\x05\x00\x00\x00\x00")      # lea rax,[rip+disp32]
        fix.append((pos + 3, "table", name))
        tables_va[name] = None
        jpos = _store_and_jump(code, after)
        fix.append((jpos + 1, "rel32", after))
        # remember where this table goes, appended after all code
        pending_tables.append((name, table))

    pending_tables = []
    lea_table("xt", HAWAII_XT)
    lea_table("pro", HAWAII_PRO)
    blocks["bon"] = len(code)
    # lea rax,[rip+disp32] to the existing table: a RIP-relative reference survives relocation,
    # while a mov rax,imm64 in a section with no .reloc entry would not.
    pos = len(code)
    code.extend(b"\x48\x8d\x05\x00\x00\x00\x00")
    fix.append((pos + 3, "rel32", EXISTING_BONAIRE_TABLE))
    code.extend(b"\x52\x48\x8b\x51\x48\x48\x89\x82\xc8\x15\x00\x00\x5a")
    jpos = len(code)
    code.extend(b"\xe9\x00\x00\x00\x00")
    fix.append((jpos + 1, "rel32", after))

    for name, table in pending_tables:
        while len(code) % 4:
            code += b"\x00"
        tables_va[name] = base_va + len(code)
        code += table_bytes(table)

    out = bytearray(code)
    for off, kind, target in fix:
        if kind == "rel8":
            rel = blocks[target] - (off + 1)
            assert -128 <= rel <= 127, (target, rel)
            out[off] = rel & 0xFF
        elif kind == "rel32":
            struct.pack_into("<i", out, off, target - (base_va + off + 4))
        elif kind == "table":
            struct.pack_into("<i", out, off, tables_va[target] - (base_va + off + 4))
    return bytes(out), tables_va, blocks


if __name__ == "__main__":
    blob, tables, blocks = build(0x200000)
    print("stub bytes:", len(blob))
    print("tables at:", {k: hex(v) for k, v in tables.items()})
    print("blocks at:", {k: hex(v) for k, v in blocks.items()})
