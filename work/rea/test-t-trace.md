# Test T: where the 0x7306 escape lives, and why the sites are not constants

## The UMD side (`ati3duag.dll`, x64, sha `247aba9d…`)

- It imports **only WIN32K `Eng*`** functions; its escape path is `EngDeviceIoControl`
  (IAT slot `0x10576fd8`) with four call sites: `0x1ed14`, `0x1ed60`, `0xc98f2`, `0xca210`.
- The `0x7306` escape code is not an argument at any of those four; it is loaded into **EDX** as
  `BA 06 73 00 00` at **74 sites** across the UMD, each followed by a register setup and a callback
  (`FF D0` / `FF 15`). So the UMD's escape calls go through a callback with the code in EDX, not
  through `EngDeviceIoControl` directly.
- `GB_ADDR_CONFIG`'s index is **not a constant** in the UMD. The one `0x2630` byte match
  (`0x2d0d28`) is data inside `mov dword [rcx+0x30], 0x26` followed by `c7 ... 0d 00 00 00` - a
  struct field, not a register address.

## The server side (`ati2dvag.dll`, `ati2cqag.dll`)

Both drivers carry **three** `0x7306` sites each, and they are a **code dispatch**, not calls:

```
ati2dvag 0x2e222  CMP EAX, 0x7306 ; JE ...
ati2dvag 0x2e339  CMP EDX, 0x7306 ; JE ...
ati2dvag 0x2f0fa  CMP EDX, 0x7306 ; JNE ... ; test r9 ; CMP dword [r9+4], 0x60040100 ...
```

At `0x2f0fa` the handler checks an input command word (`[r9+4] == 0x60040100`) before choosing a
path - the escape carries **sub-commands** and takes its register/offset from the input structure.

`GB_ADDR_CONFIG`'s index (`0x2630`) and the mirror (`0x3BD3`) are constants in **neither** binary.

## What that means for the cut

The three redirect sites cannot be found by matching a constant, because the register the escape reads
is supplied at runtime. Locating them needs one of:

1. a decompile of the handler at `ati2dvag 0x2f0fa` and its sub-command table, to learn which input
   field carries the register and which sub-command means "read GB_ADDR_CONFIG"; or
2. a runtime capture of the escape on the guest (the input structure as the UMD sends it) - a boot,
   and therefore dc's word.

The INF half of the task is done and tested (both DIDs bound). The Test T half is at this fork, and
no patch is invented before the site is known.

## The register addresses, corrected (2026-12-15)

The earlier search used the wrong constants. From the radeon header (`cikd.h`) and our own driver:

| name | value | evidence |
|---|---|---|
| `GB_ADDR_CONFIG` | **0x98F8** | `cikd.h:1200` |
| `UVD_UDEC_ADDR_CONFIG` (Linux offset) | 0xEF4C | `cikd.h:2067` |
| the XP mirror the driver writes | **0x3BD3** | **12 sites** in `stageE` (and the superset candidate), matching plan/0004 |

So plan/0004's `0x3BD3` is the XP-side mirror, and my search for it in the UMD was right to fail: the
UMD does not name the mirror, it names `GB_ADDR_CONFIG`.

## The UMD's GB_ADDR_CONFIG sites

`ati3duag.dll` has **five** `0x98F8` references (`0x43ebc`, `0x55973`, `0x559a0`, `0x55a3c`,
`0x9040b`), all `mov reg, [reg+0x98F8]` **field reads**, and every one sits within `0x300` bytes of a
`BA 06 73 00 00` escape. There are **no writes** to `[reg+0x98F8]` (the cache is filled elsewhere, by
a copy rather than a store with that displacement).

`ati2cqag.dll` carries three `0x98F8` references (`0x102c2`, `0x186e8`, `0x1f91b`); `ati2dvag.dll`
carries none.

## The server-side dispatch, decoded

`ati2dvag` at `0x2f0f4`..`0x2f165` is a thin validator per escape code:

```
test byte [rax+0x16f4], 1        ; the escape path is available
cmp edx, 0x7306 ; jne ...        ; the code
test r9, r9 ; je ...             ; an input buffer
cmp r8d, 0x10 ; jb ...           ; at least 16 bytes
cmp dword [r9+4], 0x60040100     ; the input magic
jmp <core>                       ; same core as the 0x1100 path (magic 0x10016, [r9+0x18]==1)
```

So the escape carries a validated command block and hands to one core; the register/offset is inside
that block, not a constant. The three sites the plan names are therefore the *request builders* in the
UMD, and the next step is the one that fills the `+0x98F8` cache or the block - a data-flow trace from
the five reads to the block's fields, not a constant substitution.

## The cache is read five times and never stored at that displacement (2026-12-15)

Every occurrence of the `+0x98F8` displacement in `ati3duag.dll` (five) is a **load**:

```
0x43ebc  8b b0 f8 98 00 00        mov esi, [rax+0x98F8]
0x55973  8b 88 f8 98 00 00        mov ecx, [rax+0x98F8]
0x559a0  8b 88 f8 98 00 00        mov ecx, [rax+0x98F8]
0x55a3c  8b 88 f8 98 00 00        mov ecx, [rax+0x98F8]
0x9040b  8b 88 f8 98 00 00        mov ecx, [rax+0x98F8]
```

There is **no store** to `[reg+0x98F8]` anywhere in the DLL (no `89`, no `c7`, no 16-bit form), so the
field is populated by something other than an instruction with that displacement - most plausibly a
copy into a larger block, or a shared buffer the driver writes through the escape's output.

## What that does to Test T's premise

plan/0004's Test T says "redirecting the UMD's **three escape-call sites** in `ati3duag.dll` to read
the mirror". On this UMD:

- the five `GB_ADDR_CONFIG` references are **cached-field reads**, not escape requests;
- none of them carries the register value, and there is no store to redirect;
- the `0x7306` escape itself takes a validated command block (`0x60040100`, size >= 0x10) and hands
  to a shared core, so the register is runtime-supplied; and
- plan/0004's own finding says Test T "is a valid technique but **turned out not to matter** for the
  symptom it was aimed at".

So the task's Test T half may not be implementable as specified. The two honest options:

1. **Retire the Test T clause**, citing plan/0004's Finding 3 and this trace, and keep the INF half
   (done and tested) as the task's content - a decision, like call/0050, rather than a patch that
   would target a cached read; or
2. **Capture the escape at runtime** on the guest (the input block the UMD builds), which is a boot
   and needs dc's word.
