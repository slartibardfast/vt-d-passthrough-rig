# The SMC family delta, cut to the XP-idiomatic form (2026-12-14)

Per work/rea/divergence.tsv's `identity_source` and `smc_uploader_bracket` rows and AGENTS.md's
guiding principle, the first understood cut is the FAMILY only — no Win7 bracket, no query bus.

## What our driver has (measured)

- `TF_PhwCIslands_UploadFirmware` (function `0x10B0A0`, packed): a two-bound guard at `0x10B105`
  — `cmp [rbx+8],0x14 / jc fail; cmp [rbx+8],0x28 / jnc fail` — then the accept path loads
  `r8d = [rdi+0x3fc]`, `lea rdx, [rip+0x240df1]` (= image table `0x34BF10`) and calls the
  uploader. The failure path is the record's `[2660]` assert ("No proper smc firmware is found
  based on for this ASIC variant!", `cislands_hwmgr.c[0xA64]`).
- A second guard (`0xFEEC6`, the record's dispatch site) rejects the same family.
- Our device record (`.data` `0x2035D0`) carries the family tag **`0x78`** for Hawaii, supplied
  from the DID the XPDM video port hands the miniport.

## The delta (`fixtures/graft/manifest-smc-family.json`)

Two one-byte data patches plus the checksum: the upper bounds of both guards go `0x28 -> 0x79`,
so the guard's range becomes `[0x14, 0x79)` — our table's range, admitted by our own family tag.
Rationale in XP terms: the bound is data for our DID-keyed family table, not a Win7 constant; the
family is derived from the DID we already own.

Built offline: `work/candidates/smc-family.sys`, sha256 `2cd4c4b9…` (base `stageE` `8a77818c`).

## Emulation result (offline, no card)

On the patched candidate, entered at the guard with our family tag in place: family `0x78`
**passes both compares and reaches the upload call** with `RDX = 0x34BF10` (the image table the
driver itself passes) and `R8 = 0xA5A5` (the argument read from `hwmgr+0x3fc`). On the base the
same entry takes the failure path. That is the family half proven offline.

## What this delta does NOT do, and why

It does not change the image. The uploader receives the table at `0x34BF10` — our driver's own
image-table entry — and whether that entry's content is a loadable ucode for Hawaii is the next
question, answered from the table and the slot (the donor blob is register data, per the map).
Booting this candidate would exercise an image path not yet understood end to end; that is why the
boot is dc's call and comes after the image entry is read.

## The image descriptor: Hawaii-sized, empty source (2026-12-14, second pass)

The accept path's `lea rdx, [rip+…]` names the descriptor at **`0x34BF10`** (`.data`):

| field | value |
|---|---|
| count | 1 |
| load address | **`0x20000`** (SMC SRAM) |
| size | **`0x1FDEC`** |
| source pointer | **`0x32C120`** |
| script (at `+0x50`) | `{0x70, 0x04400000}`, `{0x71, 0x80C01803}`, `{0x72, 0x00004004}`, `{0x73, 0x00000100}` |

**The source buffer is empty in the file**: at `0x32C120` the first 21 bytes are zero and only a
short six-byte run (`0B 10 03 00 00 01`) is nonzero before the zeros resume. So the descriptor is
a runtime-filled buffer, not a packaged image.

**The size is the finding that matters:** `0x1FDEC` is **exactly** the payload size of Linux's
`hawaii_smc.bin` (130,796 bytes = 256-byte header + 130,540 = `0x1FDEC` of ucode). The XP driver's
descriptor is already sized for Hawaii's own ucode, loaded at `0x20000` — the same address the
map's stalls cluster at. The peer's 60,574-byte donor is too small for this descriptor; the Linux
ucode fits it exactly.

**What this does to the delta:** the family half is proven offline; the image half is now a
concrete, understood target — fill the runtime source (equivalently, point the descriptor at a
packaged copy) with the `hawaii_smc.bin` payload this card's own Linux driver loads, at the size
and address the driver's descriptor already states. That is an XP-idiomatic data decision, not a
copied Win7 routine, and it is testable offline before any boot.
