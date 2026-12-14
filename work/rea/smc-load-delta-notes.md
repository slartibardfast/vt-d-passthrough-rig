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
