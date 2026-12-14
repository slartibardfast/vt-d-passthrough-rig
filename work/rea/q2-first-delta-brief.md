# Q2's first delta: the Hawaii case in our powertune select

## The site, pinned

`PhwCIslands_InitializePowerTuneDefaults` (`FUN_0012a73c`, VA `0x12A73C`, file `0x119D3C`):

```
8b 41 04            MOV EAX, [RCX+4]          ; the DID the XPDM record carries
48 8b 71 48         MOV RSI, [RCX+0x48]       ; the hwmgr private
2d 40 66 00 00      SUB EAX, 0x6640           ; switch on DID - 0x6640
...                 JE/DEC chain for 0x6640, 0x6641, 0x6650, 0x6651, 0x6658, 0x665c, 0x665d
                    default: store the Bonaire table, assert Unknown C.I. Device ID [209]
```

Our card's DID `0x67B0` is not in the chain (`tests/test_powertune_select_premise.py` pins both the
`SUB EAX,0x6640` shape and the absence of every Hawaii DID).

## What the delta needs

Two pieces, and neither exists in our image:

1. **The Hawaii table constants.** Win7 selects them by DID - `0x67B0/0x67B8`, `0x67B1/0x67BA`,
   `0x67B9/0x67BE` - from `0x3374C0`, `0x337510`, `0x337560`. Our equivalent structs are absent
   ("four ci_pt_defaults structs absent from our select chain"). The values must come from the
   **radeon oracle** (`ci_pt_defaults` for Hawaii), the same way the peer-site translations were
   done, and be carried as our own family tables - not copied from `atikmdag`.
2. **A select case.** The chain is a difference switch with no spare slot, so the case is a small
   inserted stub: read `[rcx+4]`, compare against the three Hawaii DID pairs, store the
   corresponding table pointer at `[priv+0x15c8]`, then jump to the label after the select
   (`0x12A7E3`) instead of the assert path. `graft.py`'s `add-section` carries the stub; a 5-byte
   entry patch redirects the function to it.

## Cut and gated (2026-12-14)

The oracle values are radeon's `defaults_hawaii_xt` / `defaults_hawaii_pro` (ci_dpm.c), and the
struct is 80 bytes - the 0x50 stride the Win7 tables use. The stub is built by `powertune_stub.py`
and **executed in unicorn before it is grafted** (8 tests: both Hawaii pairs get their tables, the
`0x67B9/0x67BE` pair keeps our existing table, another CI DID takes the original path untouched).
The slot is the five-byte `sub eax,0x6640` at `0x12A74F`, replaced by a far `jmp`; the stub reads
EAX (already the DID), and for a non-Hawaii DID performs the displaced subtraction and jumps to the
original chain at `0x12A754`.

`graft-check` gained a declared-`output_size` path, because `add-section` had no checker at all
(two tests). The delta:

```
PASS ci-did-switch: 8526336 bytes, sha256 6ec119f5…, behavioral changes range-bound
emulation-gate: guard-reject ok, guard-accept ok, smc-copy ok, PASS
```

**Function-level check (2026-12-14):** `tests/test_powertune_select_emulated.py` runs
`FUN_0012a73c` itself on the patched candidate: with our DID `0x67B0`, control reaches the label
after the select with the Hawaii XT table stored (verified by its `0xB0000` gradient) and the assert
printer never called; with a control DID it performs the displaced `sub eax,0x6640` and lands on the
original chain head. The task's check is met.

**Two defects the emulation caught, both in the stub itself:** the table reference is RIP-relative
(a `mov rax,imm64` would not be relocated in a section with no `.reloc` entry), and the stub must be
built at the section's *preferred* VA (`image base + RVA`), not the RVA alone - the first attempt
jumped 0x10000 short and unicorn faulted on the unmapped read.
