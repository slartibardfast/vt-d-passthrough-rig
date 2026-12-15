# The two invalid ladder boots (2026-12-15)

Both were booted before the graft defect in the added section header was found. They are not row
data and are excluded from the attribution row's counts; the runs themselves are parked under
`work/runs/invalid-20261215/`. `attribution-row-judge.py` grades both INVALID.

## Runs

| row | run directory | bugcheck | parameters | driver | address | base | offset |
|---|---|---|---|---|---|---|---|
| 1 (superset) | `work/runs/invalid-20261215/attr-r1-superset-20261215T125838Z` | `0x00000050` | `0xFFFFFADFAB803000`, `0x0000000000000008`, `0xFFFFFADFAB803000`, `0` | `ati2mtag.sys` | `0xFFFFFADFAB803000` | `0xFFFFFADFAAF87000` | `0x87c000` |
| 2 (r3) | `work/runs/invalid-20261215/attr-r2-r3-20261215T132009Z` | `0x00000050` | `0xFFFFFADFAB7C3000`, `0x0000000000000008`, `0xFFFFFADFAB7C3000`, `0` | `ati2mtag.sys` | `0xFFFFFADFAB7C3000` | `0xFFFFFADFAAF47000` | `0x87c000` |

Parameter 1 is the faulting address and parameter 8 is an instruction-fetch fault. Both fault at
base + `0x87c000`, the first byte of the added `.ptstub` section.

## Cause

`graft.py` wrote the section header's `Characteristics` at offset 32 of the 40-byte entry; the field
is at offset 36 (32 and 34 are the relocation and line-number counts). The added section header
therefore carried `Characteristics = 0x0`, and the loader mapped the stub as non-executable data.
The defect is fixed in the rig tree with `tests/test_graft_section_characteristics.py` pinning the
header invariants, and the four rungs were rebuilt.

## Corrected arms

| arm | candidate sha256 (current) | defective sha256 (not to be booted) |
|---|---|---|
| bare | `8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5` | unchanged |
| r1 | `dc8d2651475a6b3c9c0c0b5845725df1facf9d51c727bfbd42091a70e0179d09` | unchanged |
| r2 | `37632e919111b96e399b52323782db26a6aa0ffddf27d5f3392861d33a2d3b32` | `c7bc0f55…` |
| r3 | `c1d0332f5f00dcb536f203c55ad6b566a67ac414f2dcddd57f668c8550704a96` | `f1ade432…` |
| superset | `54835c003060e839e0fb7fa6799fca26c8e0d65faef0b30e779a8295daf21b8b` | `16a24a82…` |

The five arm images were re-staged with the corrected drivers and their hashes recorded in
`work/evidence/attribution-20261215/channels.tsv`. The registration is amended by
`call/0054-amend-the-attribution-row-before-any-valid-row.md`: no valid row had been judged, and a
crashed candidate is replaced and never counted.
