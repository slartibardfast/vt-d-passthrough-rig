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
