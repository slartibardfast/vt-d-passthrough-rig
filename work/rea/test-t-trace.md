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
