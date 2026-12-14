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
