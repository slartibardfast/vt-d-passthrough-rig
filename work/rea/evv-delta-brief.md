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
