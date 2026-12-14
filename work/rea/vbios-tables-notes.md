# The 290X VBIOS tables: what is identified, what is open (2026-12-14)

ROM: `290x-vbios.rom`, 131,072 bytes, 0x55AA header; ATOM structure at 0x214
(`24 00 01 01` then the `ATOM` marker, then the version words, PCIR at 0x23A).

## Identified against the plan/0004 A.6 oracle (hwprobe measurements on this card)

| table | ROM offset | header | A.6 oracle | verdict |
|---|---|---|---|---|
| PowerPlayInfo | `0xA582` | size 648 (`0x288`), format rev 6, content 1 | 648 bytes | size matches; the internal PPLIB layout is OPEN, see below |
| ASIC_ProfilingInfo | `0xB2C4` | size 148 (`0x94`), **format rev 3**, content 1 | rev 3.1, 148 bytes | **matches exactly** |

Both are the only candidates of their exact size with sane header revisions; the profiling table's
rev-3.1 identity is confirmed twice over (size and revision).

## Observed but not yet decoded

- the PowerPlay table's bytes contain `e8 03` (1000) near the head and clock-like sequences
  (`c4 00` = 196, `d3 03` = 979, `58 02`, `7d 00`, `84 03`), consistent with clock values in MHz;
  the field offsets do not sanity-check against a guessed PPLIB layout, so **the decode waits on
  radeon's `atom_pplib.h` struct definitions being read and laid out exactly** — guessing offsets
  is how a decode becomes fiction.
- `GetVoltageInfo` (A.6: 682 bytes) is not found by a common-header size of 682 in either the
  682 or 686 form; hwprobe's count may exclude or include the header differently, so the table's
  identity needs its own pass (search by the voltage-object content shape, not by one size).

## Why this stops here rather than guessing

AGENTS.md's guiding principle: understanding before action. A VBIOS decode is data we will carry
into the XP miniport; a field read at the wrong offset would be a transposed constant pretending to
be measured. The identified rows above are cross-checked against an independent measurement of this
exact card (A.6, hwprobe); the rest waits for the struct definitions to be read.

## The struct-definition search, and the method it forces (2026-12-14, second pass)

The PPLIB structure definitions (`_ATOM_PPLIB_POWERPLAYTABLE2/3`, `_ATOM_PPLIB_R600_CLOCK_INFO`,
`_ATOM_PPLIB_STATE_V2`, `_ATOM_PPLIB_CI_CLOCK_INFO`) are **not present in any fetchable mainline
header**: checked `drivers/gpu/drm/radeon/atombios.h` at v3.12, v3.14, v3.18, v4.9, v4.19, v5.4
and master; `drivers/gpu/drm/amd/include/atombios.h` at v4.19; `atomfirmware.h` at v4.19, v5.15,
v6.1; and `atom_pplib.h` does not exist at v4.4 through v4.16 or v6.1 (kernel.org mirrors probed
because GitHub raw rate-limited). `ci_dpm.c` consumes the types, so they existed at its build time
in a header the tree no longer ships.

**The method that follows:** the table is decoded from a parser that demonstrably reads it — our
own 14.4 driver. Both 14.4 binaries walk the same PowerPlay table (the XP driver's PowerPlay and
the Win7 driver's `PP_Tables_*`), and their parsers are in hand: decompile the table-walk in the
XP driver and read each field at the offset the parser actually uses. That is the
understanding-first route and it needs no third-party header; the A.6 sizes/revs remain the
independent anchor, and the radeon constants already cross-checked (the powertune structs) stay
the value oracle.

## The driver's own table walk, named (2026-12-14, third pass)

`PP_Tables_Initialize` (`hwmgr_processpptables.c[0x70a]`, stageE `0xe823c`) is the PowerPlay table
walk our 14.4 driver runs: it copies the table from the BIOS (`FUN_000d5314`), stores it at
`hwmgr+0x50`, then runs the parser chain at fixed body offsets — `0xe5d78` (table fetch),
`0xe5ef0`, `0xe5b28` (caps/settings bit-mapping into table ids), `0xe6358`, `0xe6678`, `0xe7dd8`,
`0xe6dfc`, `0xe71a0` — and reads a packed field at `table+0x15` into the caps mapper. The chain is
pinned byte-exact (call offsets in the test). The state and clock arrays are read by one of these
parsers; naming which one and reading its field offsets is the next decompile, and it will give
the decode the same authority the parser has in the driver.

## The parser map, read against the ROM (2026-12-14, fourth pass)

The parsers of `PP_Tables_Initialize` named and their table reads identified:

| parser | reads (table-relative) | into |
|---|---|---|
| `0xe6358` | `+0x19..+0x1e` (platform caps bytes), the `+0x2a` sub-table (`+1,+2,+4,+6,+8,+0xa,+0xc`) | caps/feature words on the hwmgr |
| `0xe6dfc` | gate `u16+0x13 > 0x57`; `+0x42`, `+0x46`, `+0x4a`, `+0x4e` (pointer sub-table via `0xe6ce0`), `+0x50`, `+0x54`, `+0x56` | `hwmgr+0x238`, `+0x23c`, `+0x240`, `+0x244`, `+0x248`, `+0x24c`, `+0x256` (powertune/thermal fields) |
| `0xe6678` | version dispatch on table id 4: `byte+2==1` & `u16+0 >= 0x59` → `0xe64d4`; `byte+2==2` & `>= 0x5c` → `0xe65a4` | the two table-version parsers |
| `0xe7dd8` | gate `u16+0x13 > 0x2d`, offset `+0x2c`, entry count at `offset+0xa` | entry counting (`0xe6758`) |

**Read against the ROM's PowerPlay table at `0xA582`:** `u16+0x13 = 0x58` — past both gates
(`0x2d` and `0x57`), which confirms the parser offsets land where the table expects them;
caps bytes at `+0x19..+0x1e` = `12 00 00 02 00 3c`; `+0x4e` = `0x132`, `+0x54` = `0x32`;
`+0x2c` = `0xc4`, and the sub-table there begins `16 00 f0 49 02 00 …` (22 entries, a 150,000
value). The powertune `+0x42/+0x46/+0x4a/+0x50/+0x56` fields read zero on this table — the
Hawaii numbers live in the profiling/powertune constants, not these legacy fields, consistent
with the table being a version-6 CI-era table.

Still open: the **state and clock arrays** — the parser that walks them is among `0xe5ef0`,
`0xe71a0` and the `0xe6758`/`0xe6fc0` pair, and the `+0x2c` sub-table (`0x16` entries) is the
current best candidate for the state array. The next pass reads those two parsers and follows
the stride the driver uses.

## The state walker, found; the clock-entry width is the last open field (2026-12-14, fifth pass)

**`0xe5ef0`** is the PPLIB state-array walker — its own asserts name it
(`0 < pPowerPlayTable->ucStateEntrySize`, `Invalid PowerPlay Table`, `statesEnd < tablesEnd`,
`clocksEnd < tablesEnd`, `nonClocksEnd < tablesEnd`). For tables at revision six or later (ours is
six) it reads, at **unaligned offsets**: `u16+9` = **state-array offset** (its first byte is the
state count), `u16+0xb` = **clock-array offset**, `u16+0xd` = **nonclock-array offset**; each state
occupies `count+2` bytes; the end-of-array arithmetic multiplies a count byte by (highest index + 1)
and bounds the result by `usStructureSize`.

**Applied to the ROM's table at `0xA582`:** state array at `+0x58`, clock array at `+0x60`,
nonclock array at `+0x7D`; **two states** (`02`), whose clock-index sets are `{0}` and `{1,2}`
(two levels and a three-way top state), and **three clock entries** (`03`) — a consistent,
structurally sound read.

**The last open field: the clock-entry width.** The entry bytes begin
`40 96 01 d0 fb 01 02 10 00 fc 1b 01 48 e8 01 20 10 00 30 75 00`. Read as 24-bit pairs they
contain the card's known figures — `0x019640` = 104,000 (10 kHz = 1040 MHz), `0x01FBD0` = 130,000
(1300 MHz), `0x01E848` = 125,000 (**1250 MHz**, the memory clock). Which pairing and stride is the
driver's is decided by the field it multiplies the count by (the `ucClockInfoSize` byte the same
walker reads) — that read is the next line of the decompile, and the decode closes with it. The
numbers themselves agree with the card's clocks, so the table is the right table and the offsets
are the right offsets.

`RIG` in the newest test is a module-level constant from the sibling test file; the test uses the
VBIOS beside it (skipped when absent).

## The master list confirms every table (2026-12-14, sixth pass)

With `_ATOM_ROM_HEADER` and `_ATOM_MASTER_LIST_OF_DATA_TABLES` read from the kernel header (the
ROM header's `usPCI_InfoOffset` lands on `PCIR` at `0x238`, which validates the layout), the master
data table at **`0x9F16`** (rev 1.1) names the decode's tables by enum index:

| id | table | offset | header |
|---|---|---|---|
| 4 | FirmwareInfo | `0xA044` | size 108, rev 2.2 — **boot clocks `+8`=30000, `+0xC`=15000** (10 kHz: 300/150 MHz) |
| 15 | PowerPlayInfo | `0xA582` | size 648, rev 6.1 |
| 31 | ASIC_ProfilingInfo | `0xB2C4` | size 148, rev 3.1 |
| 32 | VoltageObjectInfo | `0xB358` | size 166, rev 3.1 |

So table id 4 is **FirmwareInfo**, which is what `0xe6678` version-dispatches on (revs 2.1/2.2 vs
its `0x59`/`0x5c` size gates), and `0xe64d4`'s `+0x24/+0x28` reads are firmware-info fields — the
"clock value table" candidate at `0xECF6` is a **clock-dependency** table (the sclk ladder
300..2500 MHz and 125000/10 kHz), not table id 4. The PowerPlay table's own clock array holds
three CI clock entries (9-byte `usEngineClockLow/ucEngineClockHigh` pairs) whose values include
104000 (1040 MHz) and 130000/125000-class memory clocks; the exact pairing is disclosed as the
one residual ambiguity, and it does not affect the table identities or the boot clocks.

**The decode's cross-checks against independent sources:** the master-list identities and the
profiling table's size/rev match the plan/0004 A.6 hwprobe measurements of this card; the boot
clocks (300/150 MHz) match the card's boot DPM state; the voltage-object table is now found by
identity rather than by a size guess (A.6's 682-byte figure counts a different span).
