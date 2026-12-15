# The driver is SMC-driven: the firmware header names every table

## The header, parsed big-endian from `hawaii_smc.bin`

```
offset  field                 value
0x14    Version               0x0F1500
0x18    HeaderSize            0x100
0x20    EntryPoint            0x20100      (the firmware's first fetch)
0x24    CodeSize              0x19598
0x28    ImageSize             0x1FDEC      (the payload we fill)
0x2C    Rtos                  0x39570
0x30    SoftRegisters         0x3FD28
0x34    DpmTable              0x3F000
0x38    FanTable              0x3FD04
0x3C    CacConfigTable        0
0x40    CacStatusTable        0
0x44    mcRegisterTable       0x3FB40
0x48    mcArbDramTimingTable  0x3F900
```

## How our driver uses it

`FUN_0010a4d8` reads `SMU7_FIRMWARE_HEADER_LOCATION (0x20000)` plus each field offset through
`FUN_0012bc94` (SMC SRAM dword read) and stores the value in the hwmgr private struct:

| header field | priv offset | what the driver does with it |
|---|---|---|
| `DpmTable` | `+0x400` | the DPM table's SMC address |
| `SoftRegisters` | `+0x404` | read as the activity block (`FUN_001092dc` reads `+0x3c` from it) |
| `mcRegisterTable` | `+0x408` | the MC register table's address |
| `FanTable` | `+0x40c` | the fan table's address (uploaded by `TF_CIslands_Thermal_SetupFanTable`) |
| `CacConfigTable` | next | CAC configuration |

Uploads go through one function, `FUN_0012b888(addr, buf, size, priv+0x3fc)` - the same
`ci_copy_bytes_to_smc` shape radeon uses - and it has **ten call sites**, each a table: fan, DPM,
soft registers, MC registers, CAC, and the arb timing table. Reads go through `FUN_0012bc94` ->
`FUN_0012b7dc` (`CIslands_SetSmcSramAddress`: address to port `0x80`, clear bit 0 of `0x90`, read
`0x81`).

## What this means for the plan

The driver does not fetch power-management tables from the VBIOS as separate structures; it **loads
the SMC firmware, reads the firmware's own header, and programs the tables at the addresses the
firmware declares**. The VBIOS supplies the *contents* (thermal controller for the fan table, the
PowerPlay state/clock arrays for the DPM inputs), and the firmware supplies the *locations*.

So the "clock and power state table" is the `DpmTable` at SMC `0x3F000`, reached exactly the way
amdgpu reaches it, and the mechanism is already in our driver. The plan's delta asks for a *rebuild of
the peer's Tests C to G*, whose content is not in this repository; what the code shows is that the
machinery it would rebuild is present. The honest remaining work there is a verification (the DPM
levels the driver programs match the amdgpu reference), not a graft.
