# The EVV delta: the oracle is not in VoltageObjectInfo

## The table, parsed correctly

`VoltageObjectInfo` (id 32, `0xB358`, 166 bytes, rev 3.1) is a four-byte header followed **directly**
by variable-size objects - there is no entry count. Parsed that way it is clean:

| offset | type | mode | size |
|---|---|---|---|
| `0xB35C` | `0x01` VDDC | 3 (VR I2C init sequence) | 102 |
| `0xB3C2` | `0x01` VDDC | 7 (SVID2) | 12 |
| `0xB3CE` | `0x04` | 7 (SVID2) | 12 |
| `0xB3DA` | `0x02` | 0 (GPIO LUT) | 36 |

**No EVV object appears**: `VOLTAGE_OBJ_EVV` is mode `8` (`atomfirmware.h`), and no object here carries
it. The first parse that put a count at `0xB35C` produced a nonsense mode `0x66` and a 2048-byte
object, which is how the error announced itself.

## What that means for the delta

The plan's EVV task requires "voltages that match amdgpu's EVV values for this ROM". They are not in
`VoltageObjectInfo`, so the oracle is one of:

- the **rev-3.1 profiling table** (`ASIC_ProfilingInfo`, id 31, `0xB2C4`, 148 bytes) - Win7's EVV
  parser reads pairs at `pInfo+0x5da`/`pInfo+0x5ea`, which is where a rev-3 profiling struct would
  put eight id-keyed values, but the legacy struct definition that names those offsets has to be
  read before a byte is trusted (the newer `atom_asic_profiling_info_v4_1` in `atomfirmware.h` is a
  different, larger layout);
- or the Win7 `PhwIceland_GetEVVVoltages` (`0xB38E44`) decode alone.

## Where the cut stopped

No manifest was cut. The stub shape is known (a call-slot patch plus a RIP-relative table, as the
CI-device-id and leakage deltas did), and the consumer question is open: our driver has no EVV parser
at all ("zero EVV strings"), so the delta needs both the values and the accessor that uses them.
Cutting the accessor before the values are pinned would put a guessed voltage ladder into the
driver, which is the transposition this project forbids.

## The id space, from the consumer (2026-12-14)

Win7's `PhwIceland_GetEVVVoltages` (`0xB38E44`) loops `i = 0..7`, asks its voltage lookup for id
`i - 0xFF` (as a u16: **`0xFF01..0xFF08`**), rejects values above 1999, and stores *pairs* at
`priv+0x5DA` (ids) and `priv+0x5EA` (values) with the count at `priv+0x5D8` - the same
count/ids/values layout our driver has at `+0x378/+0x37A/+0x38A`.

Our caller, `FUN_001103a4`, walks dependency arrays at `hwmgr+0x68/0x78/0x88/...` and passes the
**second u32 of each {id, vddc} pair** into `PhwCIslands_PatchWithVddcLeakage`. So the table's keys
are that id space, and the leakage delta's original keys (`0xFF..0x106`) were wrong; they are now
`0xFF01..0xFF08` (candidate `8be864a1`, tests and gate re-run).

The EVV values themselves come from the driver's voltage lookup, which for this ROM reads the VDDC
voltage object - mode 3 (`VR I2C init sequence`, 102 bytes) - so porting the EVV path needs that
object's table format decoded. That is the next step, and it is why the EVV manifest is still not
cut.

## The values are runtime ATOM command results, not ROM data (2026-12-14)

Win7's lookup is `PP_AtomCtrl_GetVoltageEVV` (`0xB5B8D4`), and it is not a table read at all:

```
puVar1 = *(uint **)(hwmgr + 0x70)          // a dependency array {count, pairs}
scan pairs for pair[id] == entryId         // the 0xff01..0xff08 id
if found:
    local_res8 = 0x901; local_resa = entryId; local_resc = pair[value]
    FUN_000a5218(*(hwmgr+0x40), 0x50, &local_res8)   // an ATOM BIOS command, opcode 0x50
    *voltage = result
else: "Can't find requested voltage id"
```

So the eight EVV voltages are the **return values of ATOM command `0x50`**, driven by a pair from a
dependency array - not bytes that can be read out of the VBIOS image. The card's own ROM confirms
there is no static ladder to read: `VoltageObjectInfo` holds one VDDC object in mode 3 (an I2C init
sequence: 12-byte header then 4-byte register/data entries), two SVID2 objects with no LUT, and one
GPIO LUT with **four** entries. Nothing there carries eight id-keyed voltages.

## What this does to the EVV delta's premise

The plan asks for "voltages that match amdgpu's EVV values for this ROM". Those values are produced
at runtime by a VBIOS command handler, so an offline manifest cannot be validated against them
without either decoding the VBIOS's command-0x50 implementation or taking the dependency array's
values as the intended ladder.

Our own caller gives the second reading support: `FUN_001103a4` walks dependency arrays at
`hwmgr+0x68/0x78/0x88` and passes their vddc fields into `PhwCIslands_PatchWithVddcLeakage`. Those
fields *are* the dependency values, not command results - so the table this driver wants may be the
dependency ladder, and the id-keyed EVV lookup may be a different consumer entirely.

That is a bar question rather than a research question: the delta can be cut as "the table is filled
from the driver's own dependency arrays" (validated against the ROM's dependency tables), or it can
wait on a decode of the VBIOS command handler. No manifest is cut until one is chosen.

## Resolved: the dependency tables name the ids, the CAC column is the ladder (2026-12-14)

The VDDC dependency tables (PowerPlay `+54` sclk, `+58` vddc-on-mclk) decode as
`{usClockLow, ucClockHigh, usVoltage}` and their voltage field is not millivolts:

```
sclk      968, 0xFF02, 0xFF03, 0xFF04, 0xFF05, 0xFF06, 0xFF07, 0xFF08
vddc_mclk 968, 0xFF02 ... 0xFF08
```

The lowest state is a literal `968`; every other state is an **EVV id**. And 968 is exactly the CAC
leakage table's first column, whose next entries are 1062, 1068, 1100, 1156, 1200, 1250, 1287 - the
ladder those ids name. `tests/test_evv_dependency_ids.py` binds all three: the ids the dependency
tables use, the CAC column, and the fill stub's keys `0xFF01..0xFF08`.

So the EVV voltages for this ROM **are** the CAC ladder, and our driver already receives them: the
table `PhwCIslands_PatchWithVddcLeakage` reads is that same id-keyed table. Win7's runtime
command-0x50 conversion is a path our driver does not have (it patches from the table instead), so it
is not the source of truth for this port.

**Overlap disclosed:** `#the-evv-delta` and `#the-leakage-id-delta` are one table in this driver.
The manifest that fills it is the leakage delta's (`leakage-id.sys`); the EVV task's distinct content
is the *values*, which this binding test proves against the ROM's own dependency tables.
