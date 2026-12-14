# R9 290X reset protocol (VFIO)

Supplied by the operator (@dc), 2026-12-05, and tracked here verbatim on 2026-12-06 as the
operating law for this card. The body below is the operator's text, unedited.

**Revision, 2026-12-06:** the operator has forbidden host suspends outright, because the machine
is shared. The decision and its evidence are recorded as `call/0043` in the project repository
(`agentic-winxp-x64-r290x`), beside `call/0042`, which places the host configuration in the
launcher. The recovery ladder's S3 rung and the pre-start procedure's suspend fallback are
retired: a card whose SMC sits in the boot ROM, whose
`smc-start` fails or never reaches firmware, whose reset the tool refuses at the asked scope, or
whose reset the completion witnesses say did not finish, is refused by `pre-start-reset.sh` at
exit 5, and the recovery is the ladder's cold-boot rung, PSU off for 30 s so standby power
drains. The historical rows and verdicts that were measured through a suspend stand as records.

**Revision, 2026-12-10:** BACO is the standard rescue rung. Lane S reached three for three
(B1-boot, S-R1, S-R2) and lane O reached two for two driver-posted (O-B4, O-B5), each row a
confirmed wedge, the BACO cycle, and a judged boot; the record and evidence are in the
project's `plan/0011-amdgpu-vm-path/research/reset-gate/baco-superset-20261210.md`, and the
decision is `call/0047`. The boxed ladder's S3 row is retired with the suspend, and the rung
for a card whose previous boot failed is the BACO cycle followed by the unposted boot. On
this rig the OVMF shape posts through the ROM's EFI half when the ROM is visible, so a
driver-posted OVMF row hides the ROM BAR (`rombar=0`). The boxed BACO prohibition is
superseded; the tool still refuses a dead BAR5 or a chip already in BACO.

**Revision, 2026-12-11:** the default step is the universal reset: identity and forensics, the
BAR rewrite, the BACO cycle, the SMC halt with the production `0x7c` path's own writes, a verify
that requires the SMC halted, then the boot. The `0x7c` write and `smc-start` remain in the
tool as the fallback for a cycle that gets stuck or a wait that hits its bound. Rungs 3 and 4
of the boxed ladder merge into the default step, and the boxed BACO prohibition stays
superseded by the 2026-12-10 revision. The decision is `call/0048`, and it supersedes the
routine role of `call/0047`: the BACO cycle is the step every boot takes, and the rescue
ladder keeps its BACO rung for the shapes the step refuses. The guard on the flip judges the
first five production starts on the card side; any card-side failure in them reverts the
default to the `0x7c` step.

---

The body below is quoted verbatim and boxed: the gate's naming scan must not read
another document's numbered steps as this file's own register. The banner above is
the part this repository maintains; everything inside the box is the operator's.

````host-lint:ignore
Dec 5, 2026 · @dc

## Scope

A host-side GFX-scope config reset, run before every VM start, returns a guest-used R9 290X to a bootable state; no in-guest path exists. It passed 10 of 10 automated launcher cycles and rescued 4 of 4 wedged cards without a host suspend.

| Item | Value |
| --- | --- |
| Card | AMD Hawaii XT, 1002:67b0 at 0000:02:00.0; HDMI audio 1002:aac8 at .1 |
| Root port | 0000:00:01.1, bus 02 holds only the card |
| Host | VT-d 1.0, Linux 7.3.6-zen1, vfio-pci |
| Hypervisor | QEMU 11.1.3 |
| Guests proven | Linux amdgpu under SeaBIOS and under OVMF |
| Not proven | Other Hawaii boards, Bonaire, Windows XP x64 with Catalyst |

Every claim below rests on pre-registered trials on this one card.

## Mechanism

The card's SMC firmware carries out the reset when the magic 0x39d5e86b is written to PCI config offset 0x7c. The write alone does nothing.

| SMC state at the write | Result | Evidence |
| --- | --- | --- |
| Running firmware (clock on, PC ≥ 0x20100) | GFX, SDMA, MC, IH, display cleared; BIF, BIOS scratch, SMC untouched | 6/6 between boots, X2, X2-O, X3 ×4, 10/10 launcher |
| Running boot ROM (PC ≈ 0x3180) | Nothing cleared | X1, X1-O |
| Clock halted | Nothing cleared | X1n, session 1 |

The reset must be issued from outside the guest, by the host or hypervisor:

- Config 0x7c is Device Capabilities 2 inside the PCIe capability at 0x58. vfio-pci treats it as read-only and drops guest writes while reporting success.
- The config mirror at BAR5 + 0x4000 reads correctly but ignores writes at every width.
- A host write through `/sys/bus/pci/devices/0000:02:00.0/config` reaches the card.

A halted SMC can be restarted on the firmware image still in its SRAM. A post-S3 SMC has no image and stays in ROM.

Hold time is not critical. Holds of 0, 1, 5 and 250 ms between the write and the SMC halt left identical state on all 70 tracked registers.

## Host configuration

Block every bus-reset path once per host boot, before the first VM start. A secondary bus reset after a guest has used the card leaves it not ready (“not ready 8191ms after bus reset”), and only a cold boot recovers it. sysfs settings do not survive a reboot.

```bash
BDF=0000:02:00.0; AUD=0000:02:00.1
echo | sudo tee /sys/bus/pci/devices/$BDF/reset_method            # no reset at VFIO open
echo none | sudo tee /sys/bus/pci/devices/$AUD/driver_override   # nothing rebinds .1
[ -e /sys/bus/pci/devices/$AUD/driver ] && echo $AUD | sudo tee /sys/bus/pci/devices/$AUD/driver/unbind
```

| Reset path | Trigger | Blocked by |
| --- | --- | --- |
| Function reset at VFIO open | `pci_try_reset_function` | empty `reset_method` on .0 |
| Bus reset at VFIO close | `vfio_pci_dev_set_try_reset` | .1 outside VFIO, so the dev\_set is never wholly owned |
| QEMU hot reset at VM reset | `VFIO_DEVICE_PCI_HOT_RESET` | same as above; the kernel refuses |

Keep .0 on vfio-pci. Pass only .0 to the guest. Group viability holds with .1 driverless.

An empty `reset_method` makes QEMU's `vfio_radeon_reset` quirk eligible. It must find the SMC halted at VM start and trace `_no_smc`. A quirk that acts on a live SMC halts it in the middle of guest init, and gfx\_v7\_0 fails.

## Pre-start procedure

Run this before every VM start, second boots included. Steps 5 to 7 run only on a posted card. All MMIO is BAR5; SMC registers go through the index/data pair at BAR5 0x200/0x204.

&#91;embedded content: pre-start procedure · 3 decisions, 1 fallback\]

Unposted cards skip the reset. A halted SMC is restarted before the reset. S3 is the fallback when no firmware image remains.

1. **Preconditions.** No process holds the VFIO group. Device in D0. COMMAND = 0x0002 (memory decode on, bus master off) for the duration; restore it afterwards.
2. **BAR check.** Compare BAR0 to BAR5 in config space with `/sys/bus/pci/devices/0000:02:00.0/resource`. On mismatch: decode off, rewrite every BAR from `resource`, decode on, check again. Liveness: BIF\_RESET\_EN (0x5208) reads 0xabc906d8.
3. **Posted?** CONFIG\_MEMSIZE (0x5428) = 0 means unposted. Boot directly; the guest's VBIOS or driver posts it.
4. **SMC on firmware?** SMC\_SYSCON\_CLOCK\_CNTL\_0 (ix 0x80000004) bit 0 clear and SMC\_PC\_C (ix 0x80000370) ≥ 0x20100.
5. **smc-start,** if step 4 fails. Clear `ck_disable` (bit 0 of CLOCK\_CNTL\_0), then clear `rst_reg` (bit 0 of SMC\_SYSCON\_RESET\_CNTL, ix 0x80000000). Within 200 ms the PC must reach ≥ 0x20100. If it stays below, go to the recovery ladder (S3). Never write SMC SRAM.
6. **Scope guard.** Read RCU\_MISC\_CTRL (ix 0xC0000010) bit 1 and CC\_RCU\_FUSES (ix 0xC00C0000) bit 6. The scope is GFX when they differ. If they are equal, set bit 1 and read again. Refuse if they are still equal: equal means a whole-GPU reset.
7. **Reset.** Write 0x39d5e86b to config 0x7c through the sysfs `config` file (4-byte pwrite). Hold 50 ms. Halt the SMC: set `rst_reg`, then set `ck_disable`.
8. **Verify and log.** BAR check again; BIF\_RESET\_EN live. Write one JSONL line: branch taken, actions, write-to-halt interval, checks.
9. **Boot the guest, once.** QEMU's quirk must trace `_no_smc`.
10. **After QEMU exits.** BAR check, logged. A mismatch here points at the save and restore vfio-pci does around the VM run.

## Recovery ladder

Use the gentlest rung that names the symptom. Capture evidence first: `lspci -vvvxxx` of the card and the root port (AER UESta and CESta, DevSta, LnkSta) and the kernel log. Read AER status before every probe: a read of a dead BAR re-arms Unsupported Request.

| Symptom | Rung | Proven |
| --- | --- | --- |
| Config answers, BAR reads 0xffffffff, AER shows UR | Rewrite the BARs from `resource` (step 2) | 1/1, BAR0/BAR2 high dwords and BAR5 corrupted |
| Previous boot failed (sdma −110), SMC halted | smc-start, then the reset (steps 5 to 7) | 4/4, both firmware lanes |
| smc-start leaves the PC in ROM | Host S3 (`rtcwake -m mem -s 20`), BAR check, boot directly | 7/7 failed boots rescued |
| Rewriting the BARs fails | Secondary bus reset on 00:01.1 | Untested, parked |
| Everything above fails | Cold boot, PSU off for 30 s so standby power drains | Always worked |

A warm reboot removes less power than S3. Do not count it as a rung.

## Prohibitions

| Never | Why |
| --- | --- |
| Bus or hot reset after a guest has used the card | The card does not come back; this is a known Hawaii/Bonaire silicon issue |
| 0x7c at whole-GPU scope (RCU\_MISC\_CTRL bit 1 equal to fuse bit 6) | Untested; predicted to reset BIF and link (X5, parked) |
| Boot without the pre-start step | Unstepped boots after re-bind wedged 4 of 8; a live SMC at VM start breaks gfx\_v7\_0 init |
| Write SMC SRAM | The rescue depends on the stale image; no write has been tested |
| BACO | Untested; the VBIOS does not advertise it (ulPlatformCaps 0x18090000), although the PX strap reads set (FUSESTRAP0 0x3) |
| Read GFX, SDMA, CP or MC registers while a reset is in flight | Unsafe as completion witnesses; in-window reads stay on SMC\_PC\_C, BIF\_SCRATCH0, CONFIG\_MEMSIZE |
| Leave tool sentinel values in scratch registers | Unmark after every snap; leaked values reach the next boot |
| Read config space past 256 bytes on this host | 4096-byte reads disagree with `lspci` |

## Register reference

BAR5 byte offsets; amdgpu headers give dword indices (× 4 shown). “ix” = SMC indirect, through 0x200 (index) and 0x204 (data).

| Register | Address | Use | Known values |
| --- | --- | --- | --- |
| PCI config 0x7c (DEVICE\_CAP2) | config, sysfs only | Reset trigger, magic 0x39d5e86b |  |
| PCI COMMAND | config 0x04 | Decode control | 0x0002 during the step |
| SMC\_IND\_INDEX\_0 / DATA\_0 | 0x200 / 0x204 | SMC indirect access | Auto-increment off (SMC\_IND\_ACCESS\_CNTL 0x240 bit 0) |
| SMC\_SYSCON\_RESET\_CNTL | ix 0x80000000 | `rst_reg` bit 0 |  |
| SMC\_SYSCON\_CLOCK\_CNTL\_0 | ix 0x80000004 | `ck_disable` bit 0 | Fresh 0x01000000, halted 0x00000001 |
| SMC\_PC\_C | ix 0x80000370 | Firmware vs ROM | Firmware ≥ 0x20100, ROM ≈ 0x3180 |
| FIRMWARE\_FLAGS | ix 0x3F800 (SRAM) | Bit 0 INTERRUPTS\_ENABLED |  |
| RCU\_MISC\_CTRL | ix 0xC0000010 | Scope bit 1 | Post-S3 0x0a000000, posted 0x2a800002 |
| CC\_RCU\_FUSES | ix 0xC00C0000 | Scope bit 6 | 0x00605809 (bit 6 clear) |
| CONFIG\_MEMSIZE | 0x5428 (0x150a) | Posted test | 0x1000 posted, 0 unposted |
| BIF\_RESET\_EN | 0x5208 (0x1482) | Liveness witness | 0xabc906d8 in every state |
| BIF\_SCRATCH0 | 0x5438 (0x150e) | Steady witness |  |
| MC\_SEQ\_SUP\_CNTL | 0x28C8 (0xa32) | RUN bit 0 | Set when posted, cleared by the reset |
| BIOS\_SCRATCH\_7 | 0x1740 | Bit 0x200 ASIC\_INIT\_COMPLETE |  |
| CC\_BIF\_BX\_FUSESTRAP0 | 0x535C (0x14d7) | PX strap bit 1 (0x2): set | 0x00000003 |
| BACO\_CNTL | 0x5394 (0x14e5) | Read only | 0x00001f84 |

## Evidence

| Result | n | Trials |
| --- | --- | --- |
| Launcher pre-start step, unattended, judged pass | 10/10 | Acceptance run, Dec 4 |
| GFX-scope 0x7c with SMC firmware, next boot passes | 6/6 + 2 | Sessions 2–3; X2, X2-O |
| smc-start then 0x7c rescues a wedged card | 4/4 | X3, X3b, X3c, X3-O |
| 0x7c with SMC in ROM or halted clears nothing | 3/3 | X1, X1-O, X1n |
| Holds of 0, 1, 5 and 250 ms leave identical state | 70/70 registers | L250, L5, L1, Z0 |
| Host S3 rescues a failed boot | 7/7 | Session 3 |
| MMIO-only soft reset rescues a wedged card | 0/6 | Sessions 1 and 3, five SRBM bits |
| Rewriting the BARs restores a card whose BARs no longer decode | 1/1 | R2d, Dec 5 |
| Unposted card boots directly | 1/1, plus every post-S3 boot | Step branch `boot` |
| Config mirror write at BAR5 + 0x4000 reaches config space | 0/3 widths | T-B |

Records: `plan/0011-amdgpu-vm-path/research/reset-gate/` in the project repository, with ledger rows and digests.

## Limits and open items

- One card, one board, one host. Bonaire and other Hawaii boards are untested.
- Windows XP x64 with Catalyst **does** start SMC firmware: three completed guest boots on
  2026-12-14 (`q1-smc-load-3/4/5`) each read `smc_firmware=True` with the PC moving in SRAM
  (0x20574-class), so the firmware-running branch of step 4 is the branch our card takes and
  S3 is never reached on that path. The image those boots carried is not yet witnessed at the
  uploader's return, which is the load-time check below.
- What corrupted the BARs is unknown. The check after QEMU exits (step 10) is in place to catch a recurrence.
- SMC image integrity before smc-start is unchecked. The check is planned at the uploader's
  return (file `0xfa727`, VA `0x10b127` after `CALL 0x12bb30`), where SRAM 0x20000 must equal
  `hawaii_smc.bin` byte for byte; a post-run read cannot serve, because a running firmware
  rewrites its own SRAM.
- Whole-GPU scope (X5), bus reset as a recovery rung, and BACO are parked. The PX strap reading set reopens BACO as a candidate.
- “Identical state” covers the 70 tracked registers only.
- The upstream note to QEMU/VFIO maintainers is parked.
````
