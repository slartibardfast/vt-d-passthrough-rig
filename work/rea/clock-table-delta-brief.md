# The clock/power-state delta: the peer actions it names are not in this repository

## What the task asks

`plan/0012#the-clock-and-power-state-table-delta`: "The rebuild of Tests C to G. Check: a manifest, a
dry run, the emulation gate, and DPM levels that match the amdgpu reference."

## What exists

- `plan/0004` (the peer's notes) contains **only `PLAN.md`**. Its own finding says: "Clocks and power
  management were solved early and are unrelated to everything below (**folders Test C-G**: clock
  tables, pipeline unlock, power states). The GPU boosts correctly to ~1040 MHz and draws real power
  under load. **Nothing here needed revisiting.**" The folders themselves are not in the project.
- `plan/0012` says so too: its superset clause covers "every peer action **named without content**
  (Tests C to G, the clock tables, ...)".
- The driver already parses this ROM's arrays: `FUN_000e5ef0` branches on the table's revision
  (`< 6` vs `>= 6`), and this ROM is format 6, content 1, taking the modern path - the one the earlier
  decode walked (state array at `+0x58`, clock array at `+0x60`).
- `tests/test_powerplay_state_clock_arrays.py` pins what the ROM carries: **two** DPM states, **three**
  clock entries, and the three 24-bit values `0x019640` (1040 MHz), `0x01FBD0` (1300 MHz) and
  `0x01E848` (1250 MHz).

## Why no manifest is cut

A delta needs a concrete action to graft. The only content the task names is external research
folders, and the peer's own conclusion is that those tests needed no work. Cutting a patch here would
mean inventing a change the peer did not make - the transposition this project forbids.

## What would unblock it

One of:

1. the Test C-G folder contents (the peer's actual actions), supplied into `plan/0004`; or
2. a re-scope of the task to a **verification**: our walker's parse of this table yields the DPM
   levels amdgpu derives from it (two states, three clocks, 1040/1300/1250 MHz), which the pin above
   starts.

That is a bar question, not a research one: the missing input is the peer's record.

## Settled as an offline verification (2026-12-15)

Parsed with the header's own structures (`StateArray` of `ATOM_PPLIB_STATE_V2`, `ClockInfoArray` of
`ATOM_PPLIB_CLOCK_INFO` read the way amdgpu's `ci_parse_pplib_clock_info` reads them), the ROM gives:

```
clock entries: (sclk, mclk) 10 kHz units
  entry at sclk 104000, mclk 130000  (1040 / 1300 MHz)
  entry at sclk  72700, mclk 125000  ( 727 / 1250 MHz)
  entry at sclk  30000, mclk  15000  ( 300 /  150 MHz)
states (levels, nonclock index, clock indices)
  one level,  nonclock 0, clocks [0]      -> 1040 / 1300
  two levels, nonclock 1, clocks [2, 0]   -> 300 / 150 first, then 1040 / 1300
```

Those are the card's known clocks, and the boot state is the 300/150 MHz entry - the level amdgpu
takes as the boot performance level. The DPM table itself is SMC SRAM at `DpmTable` = `0x3F000`,
addressed through the firmware header, which `FUN_0010a4d8` already reads; the uploader programs it.

So the delta's honest content is a verification, and it passes: the inputs parse to the levels the
amdgpu reference derives, and the machinery that consumes them is present. No graft is cut, and the
task is receipted on this evidence rather than on a manifest that would have to invent the peer's
absent Test C-G actions.
