# The Win7 Hawaii PowerPlay path — initial map (2026-12-14, task plan/0012#the-win7-hawaii-powerplay-path-mapped)

Image: `work/rea/win7-x64-atikmdag.sys`, sha256 `119c8549…` (WB6A_INF/B171094, machine 0x8664,
15,376,384 bytes). ImageBase 0x10000. Ghidra VAs in this file are ImageBase-relative as the REA
inventory reports them. Every claim below is pinned by bytes in
`tests/test_win7_map.py` (skipped, never faked, when the image is not ingested).

## Corrections this session

- The file first ingested as `win7-x64-atikmdag.sys` was the package's **x86** driver (`WB_INF`);
  its donor carve at `0xBFFA13` matches the committed donor's provenance. The x64 driver is
  `WB6A_INF`, now under the x64 name. See FINDINGS.md.
- Match hop 2, corrected: pack3 x64 vs Win7 **x64** shares **336 identical body hashes (353 left
  functions)** — same-arch, same-era functions transplant byte-exact. The earlier zero-identity
  finding was x64-vs-x86 and stands only as a cross-arch negative
  (`sessions/bodies-pack3x64-vs-win7x64.json`, match evidence `ev_f889f3a9…`).
- The committed donor blob sits in both drivers: x86 `0xBFFA13` (the provenance carve) and x64
  **`0xDAB0AB`**.

## Where the PowerPlay code lives

`PAGE_PPL` (VA `0xb0e000`, 0x9b200 bytes) carries the CIslands PowerPlay tasks. String anchors:

| string | VA | referenced from |
|---|---|---|
| `No proper smc firmware is found…` | `0x202050` | `.text` lea at `0xa6e9c`, in the selector `0xa6e0c` |
| `Invalid ASIC family` | `0x2061c8` | **15 lea sites, all in PAGE_PPL** (functions `0xb2abe4`, `0xb35aa4`, `0xb40200`, `0xb50cbc`, `0xb6d904`, `0xb6de98`, `0xb6df28`, `0xb6dfb8`, `0xb6e048`, `0xb6e0e4`, `0xb6e174`, `0xb6e5b8`, `0xb6e75c`, `0xb6e868`, `0xb7b250`) |
| `Unknown C.I. Device ID` | `0x218e58` | one lea at `0xb872e3`, function `0xb87220` |

The 15 sites match the record's reading: every CIslands task head carries its own family guard.

## The guard fail shape (measured, all inspected sites)

After the family check, each fail path leas the assert's four arguments (function name, source
file, format, message: the string here is one of them), calls the print helper
(`e8 rel32`), reads the debug flag (`83 3d <disp> 00`, a `.data` byte), and `74 01 cc` — int3
only when the flag is set — then `b8 02 00 00 00` (return 2). Same shape as ati2mtag's, with the
print helper and flag shared per site cluster.

## The SMC selector and uploader: `0xa6e0c` (.text)

The function's head is the SMC start sequence itself, in the ci_smumgr order the rig's QEMU
patch 0003 reproduces:

```
40 53                push rbx
48 83 ec 30          sub rsp, 0x30
45 33 c9             xor r9d, r9d
ba 80 00 00 00       mov edx, 0x80            ; SMC misc/clock argument
41 b8 04 00 00 c0    mov r8d, 0xC0000004      ; RCU_UC_EVENTS
48 8b d9             mov rbx, rcx
c7 44 24 20 80..     mov [rsp+0x20], 0x80     ; boot-seq-done mask
e8 ...               call <ind_wait>          ; wait RCU_UC_EVENTS & 0x80
```

then further `0x80`/`0xC0000010`-style indirect calls, then the family gate and image selection:

```
83 7b 08 14          cmp [rbx+8], 0x14        ; hwmgr->chip_family
73 1c                jae <select>             ; family >= 0x14 continues
48 8d 15 <disp>      lea rdx, [rip+0xcd8407]  ; a .data table (VA ~0x110f010)
41 b8 00 00 02 00    mov r8d, 0x20000         ; the SMC SRAM destination
```

Reading: the Win7 uploader's family gate opens at `0x14` and selects the image into SMC RAM at
`0x20000` — the destination and entry neighbourhood the stalls' PCs cluster around. The
family-vs-image table walk after this gate, the method-set installer, the registration/mask
layer, the EVV parse and the completion marker are the map's remaining items; each gets its own
pins as the REA decompiles land. The harness (`emulate.py`) can drive this function against the
SMC bus once the bus models the system-register writes (`RESET_CNTL`/`CLOCK_CNTL` release)
behind the upload — that is the behavioural pin that replaces guessing at the accept path.

## The upload and start, end to end (2026-12-14, second pass — REA decompiles)

Ghidra's own names from the assert arguments: the uploader is
`Iceland_UploadSMCFirmwareImage` (`hwmgr_iceland_smumgr.c[449]`), its caller
`SmuIceland_ReloadFirmware` (`hwmgr_iceland_smumgr.c[772]`).

**The uploader, `0xa6e0c` (pseudocode, REA evidence `ev_dab8ba7c…`):**

```c
ind_wait(hwmgr, 0x80, 0xC0000004, 0, 0x80);      // RCU_UC_EVENTS & BOOT_SEQ_DONE
ind_write(hwmgr, 0x80, 0x80000010, ind_read(...) | 1);   // MISC_CNTL | 1
halt_prep(hwmgr);                                 // 0xa6c4c, 0xa6994
if (hwmgr->chip_family < 0x14) {
    smuSramUpload(hwmgr, &DAT_00d7f280, 0x20000); // the whole SRAM image
    return 1;                                      // success
} else {
    assert("No proper smc firmware is found based on for this ASIC variant!",
           hwmgr_iceland_smumgr.c[449], Iceland_UploadSMCFirmwareImage);
    return 2;
}
```

The accept bracket is family **< 0x14** — the opposite edge from ati2mtag's `[0x14, 0x28)`.
Win7's numbering runs in the iceland_smumgr module's own class, and on working Win7 Hawaii
systems this uploader is never scheduled for Hawaii at all (the STAGE-F finding): the
memory-controller setup happens under the SMC-firmware path. `DAT_00d7f280` is a raw SRAM image
(first 16 bytes `01 00 00 00 00 00 00 00 00 00 02 00 a0 39 01 00`), not a headered ucode.

**The SRAM upload aperture, `0xa6c90`:** validates one section, 4-byte alignment, `SMC_RAM_END`
bounds; sets the `0x92` upload-enable latch; writes the image dwords through the `0x80`/`0x81`
auto-increment aperture; clears the latch; returns 1. This is the copy mechanism our Q1 port
reproduces with the repacked donor in place of `DAT_00d7f280`.

**The start is message-based, `0xa72e0`:** the function writes the task program first —
nine `FUN_000a7200(hwmgr, id, slot)` calls, ids 10, 3, 4, 5, 6, 7, 8, 1, 2, each into a
7-word slot of a buffer at `[hwmgr+0x18]` — that task program is the registration layer the
record's STAGE-F finding pointed at. Then, unless `FUN_000a79e8(hwmgr)` already says the
firmware is loaded, it calls the uploader and requires 1; finally it writes SMC message
arguments `0x250`, `0x251`, then `0x254` with `0x5fe` — "Request SMU Load uCode" — and checks
the answer byte. The SMC is started by a message after the copy, not by an inline clock/jump
sequence.

## The donor blob is unreferenced data in its own driver (2026-12-14, xref scan)

The donor's x64 slot (`0xDAB0AB`, VA `0xe142ab`, PAGE) has **no references**: no rip-relative lea
in any section, no pointer slot anywhere in the image, and nothing within a ±0x40 window. The
whole binary carries **zero "Hawaii"/"hawaii" strings** — the 14.4 smumgr set is Iceland, Tonga
and Bermuda, and Hawaii runs under the Iceland module. The donor blob shares no content with
Linux `hawaii_smc.bin` (130,796 bytes, a different format) nor with the Iceland SRAM image.

Reading: the donor blob is **register-table data** (its head `1c 78 03 00 01 38 63 d6…` is
dword register-pair entries, and the descriptor redirect reads its `{count; entries}` tail at
`0xEC7D`) — the thing the peer's graft consumed was the **descriptor/accessor path**, not an
SMC upload. "The donor SMC never lands in SRAM" is therefore not a failure of the graft: the
blob was never SMC ucode. The firmware Win7 actually loads for CIK is the Iceland SRAM image
`DAT_00d7f280`, copied wholesale (0x20000 bytes) when its family bracket accepts.

## The registration layer's data source, and the transplant's free set (2026-12-14, third pass)

**The second upload caller, `0xa77ec`, is a wrapper:** upload (`0xa6e0c`) must return 1, then
`0xa779c` must return 1, then `0xa74ec` runs.

**`0xa74ec` is the CAC-enabled reload variant.** It reads four driver settings named
`PP_IcelandCacInfo1`..`4` (through the registry-getter `FUN_00b1998c`); from `CacInfo1+2` it
takes `ulTOCHiAddress`/`ulTOCLoAddress`, and from `CacInfo3+4` a second pair — if both pairs are
nonzero it writes the same task program (ids 10, 3, 4, 5, 6, 7, 8, …) into the TOC region those
addresses name, then requests the load. So the task-program buffer is **TOC memory whose address
comes from driver settings**, not a fixed structure. If the CAC info is absent the function
returns early with `SmuIceland_RequestSMULoadFW…skipped` printed.

**The transplant's free set, banked.** `sessions/identical-bodies-stageE-win7x64.json` holds the
**353 stageE functions whose body bytes are byte-identical to a Win7 x64 function** (left image
`stageE…8a77818c`, right `win7-x64-atikmdag…119c8549`, joined by body hash through
`tools/body_match.py`). Each pair names both VAs and the body hash. The method-set installer's
function (`0x11c484` in stageE, containing the known installer site `0x11c532`) is **not** in
that set — the family handling is exactly where the two libraries diverge, which is the
divergence map's subject.

**The record layouts, pinned (2026-12-14, constructor hunt opened).** The device-table record is
`{u32 family; u32 did; u32 flags; u32 val; u64 cfg_ptr; u64 tile_ptr}`. stageE's table
(`.data` VA `0x2035d0`, file `0x1f13d0`): `67B0` (val `0x28`), `67B1` (val `0x3c`), `6900`
(val `0x82`), then the terminator — the reduced set the XP driver ships. Win7's table
(`.data` VA `0x3048f0`): **four Hawaii records** — `67B0`, `67B1`, `67B9`, `67BE`, all family
`0x78`, val `0x28`, sharing both config pointers (`0xbd33b0`, `0x30d5c8`) — the full family set.
No `0x78` immediate is stored to `hwmgr+8` in either driver: the constructor copies the record's
family field by register, so the constructor hunt follows the table walk from the device-ID
switch (ati2mtag `0x119d2c`-region function; its not-found tail `neg; sbb; add eax,2` sits
beside it). That hunt, with the record read, is the divergence map's opening move.

## The `[209]` site's source: the Hawaii DID switch and its tables (2026-12-14, fourth pass)

Win7's `PhwCIslands_InitializePowerTune…` (`hwmgr_cislands_powertune[0xe0]`, `0xb87220`) is the
function our driver's `cislands_powertune.c[209]` assert belongs to — the SAME source file name.
Its DID switch carries explicit Hawaii cases:

| DID | powertune table |
|---|---|
| `0x67B0` (290X), `0x67B8` | `DAT_003374c0` (Hawaii XT) |
| `0x67B1` (290), `0x67BA` | `DAT_00337510` (Hawaii Pro) |
| `0x67B9`, `0x67BE` | `DAT_00337560` |
| anything else | assert `Unknown C.I. Device ID`, then `DAT_00337560` |

The `0x67B0` immediate appears in Win7's PowerPlay code at `0xb31b2a`, `0xb33d8f`, `0xb33e42`
and `0xb872b9` (the C.I. compare itself). **Our driver's copy of this switch has no Hawaii
cases** — its only `0x67B0` occurrence in the whole image is the device-table data, and its DID
switch is the `0x6640` Kaveri/SI one in `FUN_0012b13c`. So the `[209]` delta's source is now
named: port this switch and these three tables from `0xb87220`, and `[209]` cannot fire for
`0x67B0`/`0x67B1`. A further correction: plan/0004's x64 offset table puts a "device-ID switch"
at `0x119D4F`; in this binary that address is inside `LM64_GetFanSpeedInfo`, not a DID switch —
the switch the notes describe does not exist in the x64 miniport in that form.

**Still open in this task:** the method-set installer's Win7 counterpart, the EVV parse, the
three powertune tables' contents (`DAT_003374c0`, `DAT_00337510`, `DAT_00337560`) and the
clock/power state tables, and the completion marker.

## The completion marker: no positive line exists in either driver (2026-12-14, fifth pass)

Every string containing "PowerPlay" was censused in both images: **55 in ati2mtag, 74 in
atikmdag**, and every one is a function name, a format assertion, or a failure line
(`PowerPlay Hardware Manager is not initialized properly.`, `PowerPlay uninitialization failed.`,
`Missing PowerPlay Table!`, and so on). No string anywhere carries a success or completion form.
call/0015's harder half rested on the premise that a completing PowerPlay path prints a line only
it reaches; **that premise is refuted for this driver generation.** The positive witness has to
be state, and the project already has it: the SMC running with firmware (`fw=True`), the
`FIRMWARE_FLAGS` interrupts-enabled bit set, and the assert census at zero. The
completion-marker task's `pp-markers.json` amendment therefore records a state witness, and its
classifier change is a decision for dc; the map carries the census so the argument is re-runnable.

The library versions ride the same strings: ati2mtag carries `[ATI LIB=PowerPlay, 2.254]`,
atikmdag `[ATI LIB=PowerPlay, 2.316]` — the two PowerPlay generations the divergence map must
bridge.

## The EVV parse, named (2026-12-14, fifth pass)

`PhwIceland_GetEVVVoltages` (`hwmgr_iceland_hwmgr.c[0x1aa]`, win7 `0xb38e44`): it requires the
EVV platform cap (bit 8 of `[hwmgr+0x238]`), loops virtual voltage ids `0xff + i` for i in 0..7
through the AtomCtrl EVV getter (`FUN_00b5b8d4`), rejects a value `>= 2000`
(`Invalid VDDC value!`), and stores up to eight `(leakage_id, vddc)` pairs at `pInfo+0x5da/0x5ea`
with the count at `+0x5d8`. Its gate string `Iceland should always support EVV`
(`hwmgr_iceland_hwmgr.c[0x1aa]`) has two lea sites, and the failure string
`Error retrieving EVV voltage value!` has six, all in `PAGE_PPL`. **Our driver carries no EVV
string at all** — the whole EVV path is absent from ati2mtag, which is the peer's "rewritten EVV
parser" work item, now with its source site named.

## The three powertune tables, identified against the radeon oracle (2026-12-14, sixth pass)

The tables the DID switch selects are the radeon `ci_pt_defaults` structs, byte for byte. The
driver's layout is a 16-byte header — six u8s (`01 0f fd 19 05 <var>`), two pad bytes, u32
(`dte_tj_offset`), u32 (the `bapm_temp_gradient`) — then two `u16[15]` arrays; each entry is 76
bytes, followed by a 4-byte zero alignment before the next.

| table | identity | the one distinguishing field |
|---|---|---|
| `DAT_003374c0` | `defaults_hawaii_xt` | gradient `0xB0000` |
| `DAT_00337510` | `defaults_hawaii_pro` | gradient `0x65062` (the Pro part's lower board power) |
| `DAT_00337560` | `defaults_bonaire_xt` | sixth u8 `0x2D` (45, the ambient base) |

Both Hawaii entries share the same 0x2E/0x217-class arrays; the Linux radeon values are the
independent oracle and `tests/test_win7_map.py` asserts byte equality with them. This is the
`[209]` delta's payload: the switch plus these three constants, transplanted from a source whose
contents are now cross-checked against a second, independent implementation.

**Still open in this task:** the method-set installer's Win7 counterpart, the leakage-ID path
(the `[6696]` counterpart), and the DPM clock/power state tables.

## The `[6696]` site: the same function in both drivers; the gap is the table (2026-12-14, seventh pass)

The assert our driver prints 42 times per boot is `PhwCIslands_PatchWithVddcLeakage` in
`cislands_hwmgr.c[6696]`, asserting `*vddc < 0xff01` with `Voltage value looks like a Leakage ID
but it's not patched` (call site file `0xff8f6`, its four argument strings resolved: function
name, file, message, expression). Win7's counterpart is the **same function** at `0xb31780`:
it walks the `(leakage_id, actualVddc)` table (`count` at `pInfo+0x5d4`, ids at `+0x5d6`, values
at `+0x5e6`), replaces a matching voltage-ID field with the table's actual voltage (validating
`< 2000`, `cislands_hwmgr.c[0x1c3d]`), and asserts the same `*vddc < 0xff01` law at `[0x1c43]` —
the same source function, a later source line than our `[6696]`.

**The gap is upstream of the patch.** Our driver has the patch function; what it lacks is the
table's population — `PhwIceland_GetEVVVoltages` (the EVV parse, this file's earlier section),
which our driver does not carry at all (zero EVV strings). Empty table, voltages that still look
like leakage ids, 42 asserts per boot. So the `[6696]` delta is the EVV path port, which also
carries the `[209]` payload's neighbour tables. The leakage-id item in this map now reads:
function present in both, population absent in ours, fix named.

**Still open in this task:** the method-set installer's Win7 counterpart and the DPM clock/power
state tables.

## The method-set installer, named (2026-12-14, eighth pass)

`SmuIceland_Initialize` (`hwmgr_iceland_smumgr.c[0x332]`, win7 `0xa6f94`) is the smumgr's
method-set install: after the CAC/TOC setup (`PP_IcelandCacInfo1..4`, the same settings
`SmuIceland_ReloadFirmware`'s CAC variant reads) it installs four method pointers into the smu
manager object — `smuMgr+0x28 = 0xa7820`, `+0x30 = 0xa77ec` (the upload wrapper), `+0x38 =
0xa6f1c`, `+0x40 = 0xa72e0` (`SmuIceland_ReloadFirmware`) — the 44-byte block pinned byte-exact.
A `param_2` argument selects the branch: zero reads the TOC addresses from the four settings and
fails loudly without them; nonzero allocates a TOC and writes the settings back.

The record's "method-set installer that branches on the bracket to install one of two
function-pointer sets into `hwmgr+0x390..0x430`" is another mislabel, like `0x119D4F` before it:
the `+0x390..0x430` slots are hwmgr *sub-manager blocks* that `PHM_UnInitialize` (`0xb20e9c`)
tears down by calling function-pointer blocks at `+0x2b0..+0x3b0`; the smumgr's method set is
these four pointers, installed by `SmuIceland_Initialize`.

**Still open in this task:** the DPM clock/power state tables.

## The clock/power state tables: four statics, the rest is runtime (2026-12-14, ninth pass)

The static clock/power tables are the **four** `ci_pt_defaults` structs, in one chain:
`DAT_003374c0` hawaii_xt, `DAT_00337510` hawaii_pro, `DAT_00337560` bonaire_xt, and
**`DAT_003375b0` saturn_xt** (`dte_ambient_temp_base` 55, gradient `0x70000`, arrays
`0x8C,0x247,…` — the radeon `defaults_saturn_xt` byte for byte). The chain ends there: the next
block is 16-byte register-script records, and no static sclk/mclk array exists anywhere in the
image (the 1000 MHz-class constants are scattered instruction immediates). **The DPM clock and
power states are built at runtime** — from the VBIOS PowerPlay table and written into the SMC's
TOC through the aperture and message path this map has already pinned. The peer's x86 "clock
tables" (Tests C to G) have no static x64 counterpart in this driver; the work equivalent is the
runtime TOC write.

That closes the map's last item.

## The device-match table, and the record that carries the family (2026-12-14, divergence hunt, 14.4 only)

Win7 carries **two** device tables, and the earlier passes conflated them in naming:

- the **family table** at `.data 0x3048f0` (pinned earlier): `{u32 family 0x78; u32 did;
  u32 flags; u32 val; u64 cfg ptr; u64 tile ptr}` — the family/did/val descriptor a PowerPlay
  path reads once it knows the ASIC;
- the **device-match table** at `.data 0x300630` (0x20-byte records, `-1` terminator): its
  records hold the DID at `+4` and a subsystem class at `+8`, and the matcher indexes it.

`FUN_00089218` (the matcher): walks `DAT_00300634` (record 0's DID), matches the adapter's DID
and, when the caller passes a subsystem, the record's `+8`; among equal-DID records it prefers
the one whose `+0xc` value is largest (`uVar13` tracks the maximum, `uVar8` the chosen index).
On a match it writes:
- `adapter+0xe0 = record base` (`&DAT_00300630 + idx*0x20`);
- `adapter+6 = record's DID` (int);
- `adapter+10` and `adapter+0xc` = the record's `+0xc` field.

The record pointer at `adapter+0xe0` is what a later init reads to carry the family value into
`hwmgr+8`; the hunt continues from `adapter+0xe0`. The `0x6640`-switch function our driver carries
(`FUN_0012b13c`) is the same match/select layer on the 14.4 XP side — the divergence to compare is
in what each lineage's record carries and where the family lands, inside 14.4 only.

## From the record to the hwmgr: PHM_Initialize consumes the matcher's record (2026-12-14)

`PHM_Initialize` (`hwmgr_hardwaremanager.c[0x239]`, `0xb1ecb4`) is the bridge the hunt needed:
`param_1+0x1c0` — the match record `FUN_00089218` wrote — is dereferenced into `rdi`, the hwmgr at
`param_1+8` is zeroed (`memset 0x8b0`), the hwmgr is stored back into `record+0x40`, and the
caller's InitInfo (`param_2`) is copied into `record[0..2]`. The bytes are pinned:
`48 8b b9 c0 01 00 00` (the deref at body +0x8b) and `48 89 5f 40` (the back-pointer store at
body +0xc2).

Offsets corrected from the first read of the matcher: its writes are at `adapter+0xC` (the DID),
`+0x14`/`+0x18` (the record's `+0xc` field twice), and `+0x1c0` (the record base) — the
decompiler's `ushort *` arithmetic halves the apparent offsets.

Where the hunt stands: the record reaches the hwmgr constructor; what remains is the write of
`hwmgr+8` itself (the PP chip_family), which is `adapter+0x10` and is set before `PHM_Initialize`
runs. The next step is the caller chain of `PHM_Initialize` and the InitInfo's fields, then the
same question on the 14.4 XP side (`FUN_0012b13c`'s family select).

## PP_Initialize_internal: the call order that carries the family (2026-12-14)

`PP_Initialize_internal` (`support/powerplay.c[0x7f]`, `0xb0e07c`) is the top-level PowerPlay
entry, and its order is pinned by the three call sites:

1. `0xb0e182` — `FUN_00b1acf0(hwmgr, local_28)`, the **InitInfo builder**;
2. `0xb0e1d8` — `FUN_000a5a18(adapter, local_28, param_8)`, the **smumgr init** (the module whose
   uploader's accept bracket is `< 0x14`);
3. `0xb0e234` — `PHM_Initialize(adapter, local_28)`, which copies the InitInfo into the match
   record.

Earlier calls in the same function (PECI init, the hwmgr option readers at `0xb1b1e4`/`0xb1a930`,
the 12-byte copy to `adapter+0x1e0`) precede the InitInfo build. **The family value the PP guards
test must arrive through the InitInfo** (or through `adapter+0x10` set before this entry); the
next step is decompiling `0xb1acf0` and the smumgr init `0xa5a18` — those two read the adapter and
write the family. The generic store-shape scan for `+0x10` writers was tried and drowned in false
positives; the InitInfo route is the narrow one.

## The family's source: PECI_SetupInitInfo and the ASIC queries (2026-12-14)

`PECI_SetupInitInfo` (`support/peci.c[0x2e7]`, `0xb1acf0`) is where the InitInfo's family comes
from: three ASIC queries fill it —
`selector 0x27` → **ASIC Family ID** into `InitInfo[0]`, `selector 1` → ASIC ID into
`InitInfo[4]`, `selector 4` → ASIC Revision into `InitInfo[8]` — with asserts for each failure
("Could not get ASIC Family ID", "Could not get ASIC ID", "Could not get ASIC Revision"). The
immediates and the `+4` output lead are pinned. `PHM_Initialize` then copies the InitInfo into the
match record's first three dwords.

**What this means under the guiding principle (AGENTS.md):** the Win7 family arrives through a
PECI query the WDDM driver asks of its own device layer; the XP miniport's family arrives through
its device-table record. Neither is the other's form. The port must be stated in XP x64 terms:
what the miniport reads, from where, in which init callback, and why that is the XPDM-correct
source — not "atikmdag asks PECI, so patch our code to ask PECI". The three blind scans for the
final `hwmgr+8` store are recorded as failures; the next step is understanding the two models'
init contracts, not another scan.
