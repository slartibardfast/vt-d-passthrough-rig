# The power-efficiency delta: the address it names has no DID case

## The site the task names

`plan/0012#the-hawaii-case-for-the-power-efficiency-init`: "`FUN_0012b13c` has no case for `0x67B0` or
`0x67B1`. Add Hawaii's tables from the Win7 path."

`0x12B13C` resolves **inside `FUN_0012b09c`**, which is `PhwCIslands_ProgramPTConfigRegisters`:

```
if (param_2 == NULL) assert "Invalid config register table"
for each record while (*record != -1):
    type 3: accumulate a masked value in uVar7
    type 1: FUN_000e84fc(hwmgr, 0x80, reg)      // read/write through an accessor kind
    type 2: FUN_000e84fc(hwmgr, 0x3280, reg)
    otherwise FUN_000e8358 / FUN_000e83b0       // plain read / write
    write back (value << shift) & mask | ~mask & old | accumulated
```

It is a **register-table programmer**. It opens with a NULL check and walks a `-1`-terminated table;
there is no DID comparison anywhere in it. The pseudocode shows the whole body: no `0x67B0`, no
`0x67B1`, and no place a case could be added.

## Where the Hawaii case actually lives

The DID-keyed table selection is `PhwCIslands_InitializePowerTuneDefaults` (`FUN_0012a73c`), which
plan/0012#the-ci-device-id-delta already patched: our DID `0x67B0` now stores the Hawaii XT table at
`priv+0x15c8` with no `[209]` assert path. The power-efficiency init consumes exactly that pointer:

```
FUN_0012ae94 (= the power-efficiency init)
  FUN_0012bc94(hwmgr, 0x2004c, local, [priv+0x3fc])    // an ATOM command
  FUN_0012a9e8 ; FUN_0012aaec
  reads [priv+0x15c8] and copies its first bytes into priv+0x15e8..0x15ef
  ... FUN_0012ab9c ...
```

So the table this init needs is the one the CI-device-id delta installs, and the remaining piece is
the ATOM command `0x2004c` path, which is a runtime BIOS call like EVV's `0x50`.

## What that means

The task's premise is wrong about its site: `0x12B13C` cannot grow a DID case. Either the delta is
**covered by the CI-device-id delta** (the table is the same pointer), or it is the `0x2004c`
command path (not offline-validatable). A manifest cut here would be a patch to a table programmer
that has no case to add - the kind of invented change this project forbids.

Like EVV, this is a bar question: re-scope the task as covered, or name the command-path deliverable.

## Extraction for the design (dc: "spare no effort ... after extraction")

What the Win7 and radeon sides actually carry:

- Win7 has **`PhwCIslands_ProgramPTConfigRegisters`** (`0x219418` names it) - the *same* programmer
  our driver has as `FUN_0012b09c`. So this is not a function our side lacks.
- radeon's `ci_dpm.c` carries exactly one table, **`didt_config_ci[]`** (line 73), and calls it from
  one place (`ci_program_pt_config_registers`, line 596). There is **no `didt_config_hawaii`**.
- Our power-efficiency init is `FUN_0012ae94`: ATOM command `0x2004c`, then `FUN_0012a9e8`,
  `FUN_0012aaec`, then it reads `priv+0x15c8` (the table the CI-device-id delta installs) and copies
  its first bytes into `priv+0x15e8..0x15ef`, then `FUN_0012ab9c`.
- Win7's separate `PhwSIslands_CalculatePowerEfficiencyRatio` (`0xba20dc`) is a *formula* (vddc/clock
  ratio with an overflow bound), not a table selector.

So the remaining extraction is the Win7 **caller** that chooses which config-register table to program
for a Hawaii DID - the piece the plan's `FUN_0012b13c` claim points at but mislocates. The design
follows that read: either our caller needs the Hawaii table (a data+selector cut, like the powertune
select), or radeon's single `didt_config_ci` is the whole content and the delta is covered.

No manifest is cut on this half-extracted state.
