# The leakage-ID delta: the table, its source, and why it is a code insertion

## The consumer, pinned in the miniport

`PhwCIslands_PatchWithVddcLeakage`'s equivalent is `FUN_00110294` (VA `0x110294`, file `0xff894`).
It reads one table out of the hwmgr private struct (`*(hwmgr + 0x48)`):

| field | offset | width | role |
|---|---|---|---|
| count | `+0x378` | u16 | entries; **never written anywhere**, so always 0 |
| keys | `+0x37A + i*2` | u16 x N | the EVV ids `0xFF..0x106` |
| values | `+0x38A + i*2` | u16 x N | the voltage the table supplies |
| bound | `0xFF01` | u32 | the assert at `cislands_hwmgr.c[6696]` |

The struct is allocated (0x2e8 bytes) and memset in `FUN_000ff598`, which is why the table is empty
and 42 asserts fire per boot. A search for any u16 store to `+0x378` finds none: **the count is never
set**, so this delta cannot be a data fill like the SMC image was. It is a code insertion at init.

## The source, finally read correctly

The PowerPlay table at `0xA582` is **88 (0x58) bytes = `ATOM_PPLIB_POWERPLAYTABLE5`**, so its
`+0x4E` field is `usCACLeakageTableOffset`, **not** a PowerTune pointer. The earlier note that the
PowerTune read at `+0x132` was a dead end was reading the wrong struct; `0x132` is the CAC leakage
table, and it decodes cleanly:

```
ucNumEntries = 8
record i = { usVddc1, usVddc2, usVddc3 }   (6 bytes, a union with usVddc + ulLeakageValue)
```

| EVV id | usVddc1 | usVddc2 | usVddc3 |
|---|---|---|---|
| `0x0FF` | 968 | 968 | 968 |
| `0x100` | 1062 | 993 | 987 |
| `0x101` | 1068 | 1006 | 1000 |
| `0x102` | 1100 | 1043 | 1037 |
| `0x103` | 1156 | 1093 | 1081 |
| `0x104` | 1200 | 1137 | 1125 |
| `0x105` | 1250 | 1175 | 1168 |
| `0x106` | 1287 | 1193 | 1187 |

Eight entries for eight EVV ids, a monotonic ladder in millivolts. This is the data the table wants.

## What is still open before a manifest can be cut

Which of the record's three u16 is the value the miniport keys on. Win7's
`PhwIceland_GetEVVVoltages` (`0xB38E44`) is the reference: it reads ids `0xFF+i`, eight of them,
under 2000, in pairs at `pInfo+0x5da`/`0x5ea`. Reading that function decides whether the miniport
takes `usVddc1` (the ladder's leading column) or a pair from two of the columns, and therefore what
the inserted fill writes into `+0x38A..+0x397`.

The insert contract, once that is settled: after the memset in `FUN_000ff598`, write
`count = 8` at `priv+0x378`, the eight keys `0xFF..0x106` at `+0x37A`, and the eight values at
`+0x38A`, then let the existing lookup run. The graft builder's `add-section` carries the routine and
a rel32 patch at the call site; `emulation-gate.py` then runs the candidate (guard, accept path and
SMC copy) before any channel is built.

## Correction (2026-12-29): the count is written, and the fill stub never runs here

"Never written anywhere" is wrong. `FUN_00108bdc` clears the counts at `+0x378` and `+0x39a` and then
fills both tables. Its caller is `0x111649`, inside the constructor `0x111334`, just before the
consumer runs. `PHM_Initialize` picks the constructor by family: `0x78` goes to `0x111334`, and
`0x69` goes to `FUN_000ff598`. The fill stub was patched into `FUN_000ff598`, so no boot of this card
has run it. That is why every arm printed the same 42 lines: 7 ids in 6 tables. That function also
allocates only `0x2e8` bytes, so the stub would write past the end of the buffer if it did run.

The driver's reader finds nothing because it expects a revision 2 profiling table and the ROM has
revision 3.1. `evv_reader.py` replaces the lookup in that function with the EVV command.
