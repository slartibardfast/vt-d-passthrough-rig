# The Win7 Hawaii PowerPlay path — initial map (2026-12-14, task plan/0012#the-win7-hawaii-powerplay-path-mapped)

Image: `work/rea/win7-x64-atikmdag.sys`, sha256 `119c8549…` (WB6A_INF/B171094, machine 0x8664,
15,376,384 bytes). ImageBase 0x10000. Ghidra VAs in this file are ImageBase-relative as the REA
inventory reports them. Every claim below is pinned by bytes in
`tests/test_win7_map.py` (skipped, never faked, when the image is not ingested).

## Corrections this session

- The file first ingested as `win7-x64-atikmdag.sys` was the package's **x86** driver (`WB_INF`);
  its donor carve at `0xBFFA13` matches the committed donor's provenance. The x64 driver is
  `WB6A_INF`, now under the x64 name. See FINDINGS.md.
- Match hop 2, corrected: pack3 x64 vs Win7 **x64** shares **336 identical body hashes (353 left
  functions)** — same-arch, same-era functions transplant byte-exact. The earlier zero-identity
  finding was x64-vs-x86 and stands only as a cross-arch negative
  (`sessions/bodies-pack3x64-vs-win7x64.json`, match evidence `ev_f889f3a9…`).
- The committed donor blob sits in both drivers: x86 `0xBFFA13` (the provenance carve) and x64
  **`0xDAB0AB`**.

## Where the PowerPlay code lives

`PAGE_PPL` (VA `0xb0e000`, 0x9b200 bytes) carries the CIslands PowerPlay tasks. String anchors:

| string | VA | referenced from |
|---|---|---|
| `No proper smc firmware is found…` | `0x202050` | `.text` lea at `0xa6e9c`, in the selector `0xa6e0c` |
| `Invalid ASIC family` | `0x2061c8` | **15 lea sites, all in PAGE_PPL** (functions `0xb2abe4`, `0xb35aa4`, `0xb40200`, `0xb50cbc`, `0xb6d904`, `0xb6de98`, `0xb6df28`, `0xb6dfb8`, `0xb6e048`, `0xb6e0e4`, `0xb6e174`, `0xb6e5b8`, `0xb6e75c`, `0xb6e868`, `0xb7b250`) |
| `Unknown C.I. Device ID` | `0x218e58` | one lea at `0xb872e3`, function `0xb87220` |

The 15 sites match the record's reading: every CIslands task head carries its own family guard.

## The guard fail shape (measured, all inspected sites)

After the family check, each fail path leas the assert's four arguments (function name, source
file, format, message: the string here is one of them), calls the print helper
(`e8 rel32`), reads the debug flag (`83 3d <disp> 00`, a `.data` byte), and `74 01 cc` — int3
only when the flag is set — then `b8 02 00 00 00` (return 2). Same shape as ati2mtag's, with the
print helper and flag shared per site cluster.

## The SMC selector and uploader: `0xa6e0c` (.text)

The function's head is the SMC start sequence itself, in the ci_smumgr order the rig's QEMU
patch 0003 reproduces:

```
40 53                push rbx
48 83 ec 30          sub rsp, 0x30
45 33 c9             xor r9d, r9d
ba 80 00 00 00       mov edx, 0x80            ; SMC misc/clock argument
41 b8 04 00 00 c0    mov r8d, 0xC0000004      ; RCU_UC_EVENTS
48 8b d9             mov rbx, rcx
c7 44 24 20 80..     mov [rsp+0x20], 0x80     ; boot-seq-done mask
e8 ...               call <ind_wait>          ; wait RCU_UC_EVENTS & 0x80
```

then further `0x80`/`0xC0000010`-style indirect calls, then the family gate and image selection:

```
83 7b 08 14          cmp [rbx+8], 0x14        ; hwmgr->chip_family
73 1c                jae <select>             ; family >= 0x14 continues
48 8d 15 <disp>      lea rdx, [rip+0xcd8407]  ; a .data table (VA ~0x110f010)
41 b8 00 00 02 00    mov r8d, 0x20000         ; the SMC SRAM destination
```

Reading: the Win7 uploader's family gate opens at `0x14` and selects the image into SMC RAM at
`0x20000` — the destination and entry neighbourhood the stalls' PCs cluster around. The
family-vs-image table walk after this gate, the method-set installer, the registration/mask
layer, the EVV parse and the completion marker are the map's remaining items; each gets its own
pins as the REA decompiles land. The harness (`emulate.py`) can drive this function against the
SMC bus once the bus models the system-register writes (`RESET_CNTL`/`CLOCK_CNTL` release)
behind the upload — that is the behavioural pin that replaces guessing at the accept path.
