# REA sessions findings (2026-12-14, task plan/0012#the-rea-sessions-over-the-six-binaries)

Inputs are in manifest.tsv (sha256 column); sessions ran through the REA MCP server (Ghidra 12.1.4,
profile e1565267). Evidence and pair counts are on disk under sessions/.

## Sessions and inventories

| binary | sha256 (prefix) | procedures | inventory evidence |
|---|---|---|---|
| stageE-ati2mtag.sys | 8a77818c | 13,571 | ev_3cd9ddc4 |
| pack3-x64-ati2mtag.sys | 4ace2066 | 13,571 | ev_6b37a5d5 |
| pack3-x86-ati2mtag.sys | 22a46f3a | 15,858 | ev_ceef117d |
| win7-x64-atikmdag.sys | afdff78d | 27,090 | ev_52974401 |
| combined-ati2mtag.sys | f6f2e686 | 13,571 | ev_6035e3cf |
| live-carve-analysis2.sys | c4c56a11 | 4,415 | ev_05f7a235 |

The live carve itself (eabadb3a) cannot import into Ghidra: its discarded .pdata makes the PE
loader's exception markup crash ("Function entryPoint may not be created on defined data").
live-carve-analysis2.sys is the carve with the PE exception directory zeroed (the data directory
entry, not the code); its code bytes are the carve's. Recorded in manifest.tsv.

## Match hop 1: stageE vs stock pack3 x64 (the parent question, settled)

- match_native_functions (symbol basis): 192 pairs (imports); evidence ev_c2844842, exported to
  sessions/stageE-vs-pack3x64.evidence.json (42.3 MB, 14 records).
- Body-byte pairing (tools/body_match.py over the exported inventories; addresses from REA, bytes
  from the two hashed binaries): 13,365 identical body hashes covering 13,388 of 13,571
  functions; sessions/bodies-stageE-vs-pack3x64.json.
- Exactly three functions differ by hash; two carry byte edits:
  - VA 0x9f278 (file 0x8e878, 1,032 bytes): `lea eax,[rip+0xbc56f]` -> `mov eax,[rax+0x80]`
    (5 bytes at file 0x8e89b) - the descriptor-table read patch.
  - VA 0x9f680 (file 0x8ec80, 373 bytes): `jmp` -> `je` (1 byte at file 0x8edf3) - the walk guard.
  - VA 0x159010: boundary artifact, 0 differing bytes.
- The rest of the 396-byte file diff is data: the device records (0x1f13d4), the tile table
  (0x226605), the ASIC descriptor (0x226d1c..0x226d85), and the checksum (0x150).

Conclusion: stageE descends from stock pack3 x64 B166713 by two code functions and three data
regions. The peer's x64 offsets apply to our base directly; the iCafe hop does not exist. The
base-edits task (#our-base-edits-inventoried-against-stock-pack3) names each range by stage.

## Match hop 2: pack3 x64 vs Win7 14.4 atikmdag (the divergence baseline, bounded)

- match_native_functions (symbol basis): 96 pairs (imports); evidence ev_af646e4e, exported to
  sessions/pack3x64-vs-win7.evidence.json (78.4 MB, 16 records).
- Body-byte pairing: 0 identical bodies in 13,571 vs 27,090 functions
  (sessions/bodies-pack3x64-vs-win7.json).

Conclusion: no byte-identical function exists between the XP miniport and the Win7 WDDM driver,
so the Win7 Hawaii map (task #the-win7-hawaii-powerplay-path-mapped) proceeds function-by-function
through decompilation, anchored on the conserved assert strings and TF_ task names, not on body
identity. This bounds that task to the PowerPlay family instead of a whole-binary correspondence.

## Method note

The body-byte pairing reproduces match_native_functions' identical-observed-bytes basis locally,
because the tool pairs on bytes it is given and the MCP budget cannot carry 13,571 function
bodies. Inputs: REA inventories (addresses, retained evidence ids above), binaries (manifest
hashes), script (tools/body_match.py, committed beside this file in the record only if the rig
adopts it; it lives in ignored work/rea/). Ghidra names are default (FUN_<va>); the binaries are
stripped.

## Correction (2026-12-14, later): the "Win7 x64" session above was the x86 driver

The file first ingested as `win7-x64-atikmdag.sys` is the package's `WB_INF` driver, machine
x86; the donor-smc provenance carve (0xBFFA13) confirms it. The x64 driver is `WB6A_INF`
`B171094`, expanded to 15,376,384 bytes, machine 0x8664, now `win7-x64-atikmdag.sys`
(sha256 119c8549...). The committed donor blob appears in both drivers (x86 0xBFFA13, x64
0xDAB0AB), so both carry the Hawaii SMC payload. The match hop 2 numbers above
(96 symbol pairs, zero identical bodies, pack3-x64 vs the x86 driver) stand as a cross-arch
negative and are superseded for transplant purposes by the hop against the true x64 driver,
run below.
