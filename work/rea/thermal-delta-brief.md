# The thermal/uninitialization delta: the fan-table requirement and the four asserts

## The first site, read

`TF_CIslands_Thermal_SetupFanTable` is `FUN_0011acc0`. Its opening check:

```
if (*(int *)(priv + 0x40c) == 0)
    assert("Fan table is missing from the firmware", cislands_thermal.c, 0x1d5)
```

so `priv+0x40c` is a fan-table presence/config field. The only writer of that field found by a
displacement search is `FUN_00128994` (`@0x128c8b`), which stores a byte-swapped dword copied from a
source structure - part of a larger table copy, not a VBIOS fan-table parser.

## Does this ROM carry a fan table?

Its master data table (`0x9F16`, 35 offsets by table id) decodes cleanly for the known ids:
id 4 `0xA044` (FirmwareInfo), id 15 `0xA582` (PowerPlayInfo), id 31 `0xB2C4`
(ASIC_ProfilingInfo), id 32 `0xB358` (VoltageObjectInfo). The candidates for a fan table among the
remaining ids are only `0xA4DE` (size `0xC`) and `0xA50E` (size `0x74`) - nothing with the shape of
`ATOM_FAN_TABLE` at the size the Win7 path expects.

## The other three asserts

`powerplay.c[191]`, `[612]` and `[613]` are the Vddci/Vddc dependency asserts the census already
reports as "reported, not required": `[612]`/`[613]` compare `pVddciDependencyTableOnMclk` entries
against the boot clocks, and the ROM's vddci table has a single entry (clock 1300 MHz, 1000 mV)
against a 300 MHz boot clock. Closing them means either changing what the driver compares against or
supplying a table the ROM does not have.

## Where this leaves the delta

Four asserts, two files, and a fan table the ROM appears not to carry. A manifest that closes them
needs a decision on what the fan data should be - the VBIOS fan table (absent), a Win7 default, or an
amdgpu reference - before any byte is written. That is the same class of question as EVV's runtime
command and the power-efficiency task's missing DID case, so it is put to dc rather than guessed.

## All four sites, decoded (2026-12-14)

| site | condition | what the ROM gives |
|---|---|---|
| `cislands_thermal.c[0x1d5]` (469, `FUN_0011acc0`) | `*(int*)(priv+0x40c) == 0` → "Fan table is missing from the firmware" | the field is a dword, not a pointer; the only writer found is `FUN_00128994` (`TF_PhwSIslands_InitializeSmcCacTable`), which stores a byte-swapped dword there under a capability gate. The ROM has **no `ATOM_FAN_TABLE`** in its master list (v2.1 has no fan entry), and PowerPlay `+42` `usFanTableOffset` = `0xAF` points at bytes whose size field reads `0x0603` - not a fan table |
| `[612]` | `pVddciDependencyTableOnMclk->entries[0].v == VbiosBootState.vddciBootupValue` | ROM vddci entry = 1300 MHz / 1000 mV; boot state from FirmwareInfo = 150 MHz. The two **differ by data**, not by a missing table |
| `[613]` | `...entries[0].clk == VbiosBootState.mclkBootupValue` | same mismatch, clock side |
| `powerplay.c[191]` | in `support/powerplay.c` | the boot census carries **no such line** (it shows `[209]` - closed by the CI-device-id delta - and `[6696]`, closed by the leakage delta). Either it does not fire on this card or the plan's line number is stale |

## The two ways to close them, and why it is a decision

1. **Repair**: give the driver a fan table (the ROM lacks one) and make the dependency comparisons
   use the values the ROM actually carries. This needs an oracle for the fan data - Win7's default or
   amdgpu's - which is not in this repository.
2. **Do not carry the diagnostics**: the `[612]`/`[613]` checks are Win7-era consistency asserts that
   compare two VBIOS values this card's table legitimately disagrees about, and the fan assert fires
   on a table the ROM does not carry. A small branch patch would stop the census lines, and the
   emulation gate can prove the patched paths no longer call the assert printer.

Option 2 is a behaviour change (it suppresses a diagnostic rather than satisfying it), so it is dc's
call, not a delta to cut unasked.

## Can the driver read a fan table from the ROM? No (2026-12-14)

dc asked whether the driver could read the fan table from ROM and use it. Three checks say it cannot:

1. the master data table (v2.1, 35 offsets) has **no fan-table entry** - the struct has no such field;
2. PowerPlay `+42` `usFanTableOffset` = `0x00AF` → `0xA631`, whose bytes `03 06 7c 15 40 1f ...` have a
   size field of `0x0603` and do not form a fan table;
3. a whole-ROM scan for the PPLIB fan shape (`{size 0x18..0x90, rev, content}` then
   `ucFanTableFormat ∈ {1,2}`, `ucTHyst ≤ 50`, ascending `TMin ≤ TMed ≤ THigh ≤ 150`, ascending
   `PWMMin ≤ PWMMed ≤ PWMHigh ≤ 255`) finds **zero candidates**.

So the fan data is absent from this VBIOS. The driver cannot read it; it must either carry its own
policy or not run the check. The plan's own thresholds (stop the load at 90 C, abort at 95 C) are the
natural basis for an own policy, but fan ramp values are a safety choice, not a decode.

## Correction (dc's cross-reference): the fan data is in the ROM, in `sThermalController` (2026-12-14)

dc asked whether Linux carries this data. It does, and it shows where to look: amdgpu's
`processpptables.c` reads the fan information from **`powerplay_table->sThermalController`** -
`ucFanParameters` (with the NOFAN bit), `ucFanMinRPM`, `ucFanMaxRPM`, tachometer pulses - and only
consults `usFanTableOffset` for an optional table (`use_hw_fan_control` when it is zero). It is a
**struct field in the PowerPlay table**, not a separate table, which is why a whole-ROM search for a
table shape found nothing.

The ROM has it: `ATOM_PPLIB_THERMALCONTROLLER` at PowerPlay `+0x19` (offset computed from
`pptable.h`; the earlier note mislabelled these bytes "platform caps"):

```
type 0x12, i2cLine 0x00, i2cAddr 0x00, fanParameters 0x02, minRPM 0x00, maxRPM 0x3C (60 -> 6000 RPM)
```

And our own driver **already parses it**: `FUN_000e6358` reads `+0x19..+0x1e` and stores type,
i2c line/address, the NOFAN bit (`+0x1c >> 7`), tachometer pulses (`+0x1c & 0xf`), and min/max RPM
(`+0x1d * 100`, `+0x1e * 100`) into the controller struct at `+0x1c0..+0x1cf`.

So the earlier statement "the ROM carries no fan data" is **wrong** and is corrected here: it carries
no separate fan *table*, but it carries the thermal controller, and the driver reads it. The open
question narrows to what `priv+0x40c` is and why it is zero when `TF_CIslands_Thermal_SetupFanTable`
runs - a different field from the parsed controller at `+0x1c0`.

## The census: only two of the four named sites fire (2026-12-14)

Boot `q1-smc-load-3-202614T160209Z`'s own assert census:

```
84  cislands_hwmgr.c[6696]   (closed by the leakage delta)
 4  cislands_hwmgr.c[613]    (the VDDCI dependency compares - cut here)
 4  cislands_hwmgr.c[612]
 2  cislands_powertune.c[209] (closed by the CI-device-id delta)
```

**`cislands_thermal.c[433]` and `powerplay.c[191]` do not appear at all.** The task's claim that the
delta "closes" four sites is therefore an over-claim: two of them never fire on this card, and two
were closed by earlier deltas. The only live content is the dependency compares, which the two-byte
suppression closes.

Nor is the fan clause missing anything: the ROM's `sThermalController` is present and the driver
already parses it (`FUN_000e6358`), and `TF_CIslands_Thermal_SetupFanTable` is not in the firing set.

So the delta's honest content is what is cut and gated: `thermal-deps.sys` (`466d0ee4`), manifest PASS,
gate PASS, printer absent at function level.

## The mechanism is firmware-header-driven, and the driver already implements it (2026-12-14)

dc asked whether a simpler VBIOS-driven mechanism exists. It does, and the driver already has it - the
fan table's *address* comes from the **SMC firmware's own header**, not from a VBIOS table:

- `FUN_0010a4d8` reads SRAM `0x20038` (`SMU7_FIRMWARE_HEADER_LOCATION + 0x38`) through
  `FUN_0012bc94`, and on success stores the dword at `priv+0x40c`;
- `FUN_0012b7dc` (`CIslands_SetSmcSramAddress`) writes the address to port `0x80` and clears bit 0 of
  `0x90`; then port `0x81` returns the dword;
- `TF_CIslands_Thermal_SetupFanTable` builds the table **from the ROM's thermal controller**
  (`param_1+0x1d0..0x1e4`) and uploads it with `FUN_0012b888(priv+0x40c, table, 0x24, priv+0x3fc)` -
  the same `ci_copy_bytes_to_smc(fan_table_start, table, size, sram_end)` shape radeon uses.

The ucode we load declares the address: parsing `hawaii_smc.bin`'s header **big-endian** (it is BE;
little-endian reads give nonsense such as `HeaderSize 0x10000`):

```
HeaderSize 0x100   EntryPoint 0x20100   ImageSize 0x1FDEC
SoftRegisters 0x3FD28   DpmTable 0x3F000   FanTable 0x3FD04
```

So `priv+0x40c` should be **`0x3FD04`**, exactly as Linux reads it. Our driver is not missing the
mechanism; and the boot census shows `cislands_thermal.c[433]` does not fire on a boot where the SMC
loads - the fan assert was a downstream symptom of the SMC not loading, closed by Q1's delta.
