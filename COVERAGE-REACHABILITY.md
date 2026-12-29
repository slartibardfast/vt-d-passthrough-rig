# Coverage and reachability: HwInitialize toward the [6696] assert

Reading for `plan/0013#coverage-and-reachability`, produced by the coverage hooks in `emulate.py`
(`Harness(coverage=True)` records executed basic blocks, functions from `.pdata`, taken edges, and
the taken call graph with every indirect call's resolved target; `write_coverage`, `read_coverage`
and `diff_coverage` emit and diff it). Coverage files: `work/maps/coverage-<sha8>-hwinits.tsv` and
`work/maps/coverage-<sha8>-consumer.tsv` for stock (`8a77818c`, `work/rea/stageE-ati2mtag.sys`),
r3 (`179eff4b`, `work/candidates/ladder-r3.sys`) and superset (`9e0eeaf1`,
`work/candidates/superset.sys`). `tests/test_emulate_coverage.py` regenerates and pins them.

## From HwInitialize with the real VBIOS loaded

`emulate.load_vbios(290x-vbios.rom)` (sha256 `e185ed87...`) accepts and validates the real VBIOS header; its bytes are not mapped into the emulated address space, so any block reading VBIOS ROM contents would still stop; the harness then calls HwInitialize
(VA `0x7b93d0`) with a zeroed synthetic device extension (scratch page) and the image's imports
stubbed. On all three candidates emulation stops after 12 blocks / 6 `.pdata` functions with
`Invalid memory read (UC_ERR_READ_UNMAPPED)` at rip **0x97074** (block `0x97074` is reached from
`HwInitialize` via `0x7d8600`/`0x7d861d`/`0x7d8650` and the helper at `0x97074` reads an
unmapped pointer from the zeroed context). The stock, r3 and superset hwinits coverage files are
identical: **the path from HwInitialize to the cislands_hwmgr.c[6696] assert was not reached**,
and the first block where the run stopped is the block at `0x97074` (unmapped read there). The r3
fill stub at VA `0xFF603` (inside `FUN_000ff598`) is never reached on this entry.

## The nearest reachable entry on the leakage/EVV path

The harness can drive `FUN_001103a4` (VA `0x1103a4`, the caller that walks the dependency arrays
at `hwmgr+0x68/0x78/0x88/...`) into `FUN_00110294` (VA `0x110294`), the consumer that maps an EVV
id through the private table and asserts at `cislands_hwmgr.c[6696]` when the mapped value is
`>= 0xff01`. With an unfilled private struct, all three candidates cover the same 30 blocks:

- the count read `movzx r10d, word ptr [r9+0x378]` and test at `0x11029e/0x1102a6`;
- the branch `je 0x1102d2` at **`0x1102a9`** is taken on the value **word `[priv+0x378] == 0`**
  (the unfilled EVV count), so the lookup block **`0x1102ab`** (the key loop `movzx eax, word
  ptr [r8]` / `cmp eax, dword ptr [rdx]` and the value read at `0x1102c7` written to the dependency entry at `0x1102d0`) is **bypassed**;
- execution resumes at `0x1102d2` (`cmp dword ptr [rdx], 0xff01`) and the assert printer
  (`0xda64c`) fires for the id `0x10000` in the dependency entry.

With the table filled (count 8, keys `0xff01..0xff08`, values the Hawaii leakage ladder, the
shape the r3/superset `.lkstub` writes), the same entry covers block `0x1102ab`, the entry id
resolves to its CAC value and the assert is not called; `diff_coverage` reports
`blocks_added: 0x1102ab` against the stock consumer run. So the branch that bypasses the patched
leakage/EVV table read is the count-zero test at `0x1102a9`; the value that takes it is
`word [priv+0x378] == 0`. On r3 and superset this bypass is still taken whenever the r3 fill
stub at `0xFF603` has not run (or its write did not land in the private struct the consumer
reads at `[hwmgr+0x48]+0x378`), which is what the real superset boots still showing 42
`cislands_hwmgr.c[6696]` lines mean; the coverage run above could not reach `0xFF603` from
HwInitialize because emulation stops at `0x97074`, so which earlier branch keeps the fill stub
from running remains open for the `plan/0012` leakage/EVV track.

## Answered (2026-12-29)

No branch keeps the fill stub from running. `FUN_000ff598` is the constructor for family `0x69`;
this card's family `0x78` constructs through `0x111334`. The details and the replacement delta are in
`work/rea/leakage-delta-brief.md` (last section) and `tests/test_evv_reader.py`.
