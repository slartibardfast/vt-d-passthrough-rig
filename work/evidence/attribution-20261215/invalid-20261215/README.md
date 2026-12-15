# The invalid ladder boots (2026-12-15)

These boots measured defects in our own graft, not the hang. They are not row data and are excluded
from the attribution row's counts; the runs are parked under `work/runs/invalid-20261215/`.
`attribution-row-judge.py` grades all three INVALID.

## The section-header bugcheck

| row | run directory | bugcheck | parameters | driver | address | base | offset |
|---|---|---|---|---|---|---|---|
| 1 (superset) | `work/runs/invalid-20261215/attr-r1-superset-20261215T125838Z` | `0x00000050` | `0xFFFFFADFAB803000`, `0x0000000000000008`, `0xFFFFFADFAB803000`, `0` | `ati2mtag.sys` | `0xFFFFFADFAB803000` | `0xFFFFFADFAAF87000` | `0x87c000` |
| 2 (r3) | `work/runs/invalid-20261215/attr-r2-r3-20261215T132009Z` | `0x00000050` | `0xFFFFFADFAB7C3000`, `0x0000000000000008`, `0xFFFFFADFAB7C3000`, `0` | `ati2mtag.sys` | `0xFFFFFADFAB7C3000` | `0xFFFFFADFAAF47000` | `0x87c000` |

Parameter 1 is the faulting address and parameter 8 is an instruction-fetch fault. Both fault at
base + `0x87c000`, the first byte of the added `.ptstub` section.

**Cause.** `graft.py` wrote the section header's `Characteristics` at offset 32 of the 40-byte entry;
the field is at offset 36 (32 and 34 are the relocation and line-number counts). The added section
header therefore carried `Characteristics = 0x0`, and the loader mapped the stub as non-executable
data. The defect is fixed in the rig tree with `tests/test_graft_section_characteristics.py`
pinning the header invariants; `emulation-gate.py` gained the `pe-headers` check and arm staging
runs the gate before an image is written.

## The powertune stub's missing `mov rbx, rcx`

On 2026-12-15T16:51:35Z the diagnostic row-1 boot on the corrected superset (`54835c00…`, channel
image `fe150de7…`) timed out at 600 s with no bugcheck and two identical register samples. The KD
captor caught exception `0xc0000005` at `ati2mtag.sys+0x11a7e3` two seconds after the driver loaded,
and the guest froze; the run directory is
`work/runs/invalid-20261215/attr-r1-superset-20261215T165135Z`. The address is the after-select
label of `PhwCIslands_InitializePowerTuneDefaults`: the powertune stub's match paths jumped there
without executing the chain head's `mov rbx, rcx` at `0x12a754`, so `btrl $0xc,0x1f0(%rbx)`
dereferenced a stale RBX. `attribution-row-judge.py` grades the run INVALID with fault exception
`0xc0000005`, driver `ati2mtag.sys`, offset `0x11a7e3`; its judgement is saved beside this file as
`attr-r1-superset-20261215T165135Z.judged`.

**Cause and fix.** `powertune_stub.py` now emits `mov rbx, rcx` at the stub entry.
`tests/test_powertune_stub.py` checks RBX at the after label;
`tests/test_superset_candidate.py` executes the select past the after label;
`emulation-gate.py` gained the `powertune-select` check. The rungs were rebuilt and all five channel
images re-staged through the gated `stage-arm-channels.sh`.

The guard never armed on this boot (SMC clock off because the freeze preceded the SMC load); its
second invocation crashed in `hawaii_cfg_reset.Bar` on a decode-disabled state, which
`sensor-guard.py` now reports as a refusal (exit 2) rather than a traceback, so the runner re-arms.

## Current arms

| arm | candidate sha256 (current) | superseded defective sha256 (not to be booted) |
|---|---|---|
| bare | `8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5` | unchanged |
| r1 | `dc8d2651475a6b3c9c0c0b5845725df1facf9d51c727bfbd42091a70e0179d09` | unchanged |
| r2 | `fcdf8908616897735aa24d54faf69a84bb0c2158b84650054337ba66ec43029f` | `37632e91…`, `c7bc0f55…` |
| r3 | `179eff4b192f89ea3dc3580b88ca6443bf4e48ee049d4794d30b36bbe185c961` | `c1d0332f…`, `f1ade432…` |
| superset | `9e0eeaf1249a2a5c0916f7df7f8c4263718558078c6217d6a41f2f962a9db3f9` | `54835c00…`, `16a24a82…` |

The five arm images were re-staged with the corrected drivers and their hashes recorded in
`work/evidence/attribution-20261215/channels.tsv`. The registration is amended by
`call/0054` (the header fix) and `call/0055` (this fix). No valid row has been judged yet.

## The guard aborted a good boot: the CTF_TEMP decode was shifted wrong

On 2026-12-15T17:29:35Z the row-1 rerun on the fixed superset (`9e0eaf12…`, channel image
`66e3cb39…`) booted cleanly to the desktop: `ipnat.sys` reached, 100 boot-log lines, no fault, no
captor exception, session and desktop reached, and the SMC firmware running after the boot
(`smc_pc` in SRAM, clock on, firmware true, temperature 37 C). The sensor guard then aborted it with
`temperature 255000 mC is at or above the 95000 mC abort line`; the run is
`work/runs/invalid-20261215/attr-r1-superset-20261215T172935Z` and its judgement is saved beside this
file as `attr-r1-superset-20261215T172935Z.judged`. The registration says a guard abort is recorded
as an abort and replaced, never counted as a pass or a hang.

**Cause.** `sensor-guard.py` decoded CTF_TEMP as `raw & 0x1FF` and read below-range from `raw &
0x200`. `smu_7_1_1_sh_mask.h` defines CTF_TEMP as bits 9..17 (`CTF_TEMP_MASK 0x3FE00`,
`CTF_TEMP_SHIFT 9`). The live register read is `0x4A27`, which is 37 C after the shift; bit 9 of the
raw word is the field's low bit, so every odd temperature read as the 255 C sentinel. The guard also
printed its `armed:` line only under `--print-only`, so the row judge could never see that it armed.

**Fix.** `decode_temperature` extracts `(raw & 0x3FE00) >> 9` and applies the reference's
below-range check to the field; the guard prints `armed:` after its first valid sample in normal
mode as well as print-only. `attribution-row-judge.py` grades a guard abort (`abort:` or
`stop-load:` in the guard log) INVALID. Test-first: `tests/test_sensor_guard.py` pins the real
register value `0x4A27` = 37 C and the armed line; `tests/test_attribution_row_judge.py` pins the
abort grading. Four invalid boots have now been recorded and zero valid rows judged; the next boot
is the row-1 rerun on `9e0eaf12`.
