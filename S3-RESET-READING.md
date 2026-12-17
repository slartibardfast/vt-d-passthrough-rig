# Guest S3 entry and wake: does it reset the VFIO device?

Reading for `plan/0013#the-s3-safety-analysis`, from the tactical QEMU at its pin
(`qemu-hawaii-passthrough` pin `d67db3f`, QEMU 11.1.3 plus patch series 0001-0006; file and line
numbers are the patched tree `hw/vfio/*`, `hw/acpi/*`, `hw/i386/*`, `hw/core/*`, `system/*`) and
the host kernel source (`linux-zen-patched` 7.2.15, `drivers/pci/*`, `drivers/vfio/pci/*`). The
card is `0000:02:00.0` (Hawaii, 1002:67b0); `/sys/bus/pci/devices/0000:02:00.0/reset_method` is
empty (0 bytes) on this host, and the audio function `0000:02:00.1` is held driverless (AGENTS.md
"Project specifics"; `run-experiment.sh` refuses it bound to vfio-pci, lines 449-459).

## Short answer

**Yes, a guest S3 entry followed by a wake runs the VFIO device's reset path, and with the SMC
stopped (the state a guest S3 that puts the card in D3 can leave) and the XP launcher's device
options it falls through to a bus/hot reset attempt.** The wake path is a
`RESET_TYPE_WAKEUP` device reset, not `qemu_system_reset(SHUTDOWN_CAUSE_...)`: on wake QEMU runs
every resettable's hold phase, which includes both `vfio_pci_reset` (the device's legacy reset)
and `vfio_device_reset_handler` (the global VFIO reset handler). Both ignore the reset type.

This is a finding for dc before any sleep test is proposed: with `reset_method` empty the kernel
offers no reset method (`reset_works` is false in QEMU), so the radeon quirk is consulted first;
when it answers NO_SMC (SMC stopped) and succeeds in returning an error, the fall-through rung is
the bus/hot reset (`vfio_pci_hot_reset_one`), the reset the protocol forbids on this card. A
proposed call is recorded at the end of this note; no protocol change is made here.

## 1. What disables S3, and what it does not

- `-global PIIX4_PM.disable_s3=1` (i440fx) and `-global ICH9-LPC.disable_s3=1` (q35) set the ACPI
  controller's `disable_s3` property: `hw/acpi/piix4.c:562-563`
  (`DEFINE_PROP_UINT8(ACPI_PM_PROP_S3_DISABLED, PIIX4PMState, disable_s3, 0)`) and
  `hw/acpi/ich9.c:394` (init 0) with the property at `hw/acpi/ich9.c:416-418`.
- `disable_s3` only clears the S3 bit of the `etc/system-states` table QEMU publishes to firmware
  (`hw/acpi/core.c:643-650`, `suspend[3] = 1 | ((!disable_s3) << 7)` at line 647; the table is
  consumed by firmware to hide S3 from the OS). It is **not** a gate on the PM1_CNT write path:
  `acpi_pm_cnt_write` (`hw/acpi/core.c:582-606`) handles a write with `SLP_EN` and `SLP_TYP=1`
  (S3) at lines 593-603 and calls `qemu_system_suspend_request()` at line 603 without consulting
  `disable_s3`. So a guest that writes PM1_CNT S3 anyway still suspends; the property makes the
  firmware/OS not ask for S3.

## 2. The wake path

- A wakeup source calls `qemu_system_wakeup_request()` (`system/runstate.c:754-770`). The main
  loop sees `qemu_wakeup_requested()` (`system/runstate.c:906-912`) and calls
  `qemu_system_wakeup()` (`system/runstate.c:599-607`), which calls `mc->wakeup`.
- For the x86 machines (`pc`/`q35`) `mc->wakeup = pc_machine_wakeup`
  (`hw/i386/pc.c:1707`). `pc_machine_wakeup` (`hw/i386/pc.c:1675-1680`) calls
  `pc_machine_reset(machine, RESET_TYPE_WAKEUP)`; `pc_machine_reset` (`hw/i386/pc.c:1658-1673`)
  calls `qemu_devices_reset(type)` at line 1663.
- `qemu_devices_reset(type)` is `resettable_reset(root, type)` (`hw/core/reset.c:173-176`); the
  legacy QEMU reset handlers (`qemu_register_reset`) are `LegacyReset` resettable objects whose
  hold phase is `legacy_reset_hold` (`hw/core/reset.c:69-77`); it skips a handler only for
  `RESET_TYPE_SNAPSHOT_LOAD` when flagged, and calls it for every other type, `WAKEUP` included.
  Device legacy resets installed with `device_class_set_legacy_reset` go through
  `do_legacy_reset` (`hw/core/qdev.c:792-797`, installed at `hw/core/qdev.c:799-816`), which
  ignores the reset type entirely.
- The wake does **not** go through `qemu_system_reset(SHUTDOWN_CAUSE_...)`: the only
  `qemu_system_reset(request)` call is the main loop's requested-reset branch
  (`system/runstate.c:894`, with the shutdown causes at `system/runstate.c:880-896`), separate
  from the wakeup branch at lines 906-912. The wake reset is `RESET_TYPE_WAKEUP`.

## 3. What the wake reset runs on the VFIO device

Two handlers registered on every reset, including `RESET_TYPE_WAKEUP`:

1. **The device's reset: `vfio_pci_reset`** (`hw/vfio/pci.c:3771-3824`), installed with
   `device_class_set_legacy_reset(dc, vfio_pci_reset)` at `hw/vfio/pci.c:3976`. Rungs in order:
   - the device quirk `vdev->resetfn` (`hw/vfio/pci.c:3789-3792`); for the AMD CIK/Hawaii device
     ids `vfio_setup_resetfn_quirk` sets `vdev->resetfn = vfio_radeon_reset`
     (`hw/vfio/pci-quirks.c:1629-1657`, `case 0x67B0` and the Hawaii list);
   - `VFIO_DEVICE_RESET` ioctl when `reset_works && (has_flr || !has_pm_reset)`
     (`hw/vfio/pci.c:3794-3799`);
   - the bus/hot reset `vfio_pci_hot_reset_one` (`hw/vfio/pci.c:3807-3811`), unless the
     `x-no-bus-reset` property is set, which instead sets rung `"bus-skipped"` and skips it
     (`hw/vfio/pci.c:3803-3806`, property at `hw/vfio/pci.c:3934`);
   - PM reset via `VFIO_DEVICE_RESET` when `reset_works && has_pm_reset`
     (`hw/vfio/pci.c:3813-3818`).
2. **The global handler: `vfio_device_reset_handler`**, registered with
   `qemu_register_reset(vfio_device_reset_handler, NULL)` at `hw/vfio/container.c:47`; body
   `hw/vfio/device.c:56-71`. For every realized VFIO device it calls
   `vfio_compute_needs_reset`, then for a device with `needs_reset` calls
   `vfio_hot_reset_multi`. For PCI that is `vfio_pci_compute_needs_reset`
   (`hw/vfio/pci.c:2939-2944`): `needs_reset = !reset_works || (!has_flr && has_pm_reset)`, and
   `vfio_pci_hot_reset_multi` -> `vfio_pci_hot_reset(vdev, false)` (`hw/vfio/pci.c:2933-2936`,
   `2905-2908`) -> the IOMMU backend's `pci_hot_reset(..., single=false)`
   (`hw/vfio/container-legacy.c:1015`, `hw/vfio/iommufd.c:839`). With no *other* realized VFIO
   device in the dependent set, `single=false` does nothing: both implementations set `multi`
   only for a dependent device that is a realized VFIO device other than the calling one
   (`hw/vfio/container-legacy.c:1076-1092` and the `if (!single && !multi) ret = -EINVAL` at
   `1096-1099`; `hw/vfio/iommufd.c:820-837, 900-911` and `914-916`). The audio function
   `0000:02:00.1` is held driverless, not vfio-owned, so this handler does **not** issue the
   hot-reset ioctl for the card. (`single=true`, the device's own bus rung, is a different path -
   see below.)

## 4. This card: `reset_method` is empty, so `reset_works` is false

- The PCI core exposes the available reset methods in `dev->reset_methods[]`
  (`drivers/pci/pci.c:5111` list of `pci_reset_fn_methods`: device_specific, acpi, flr, af_flr,
  pm, bus, cxl_bus; `pci_init_reset_methods` `drivers/pci/pci.c:5193-5210` stores the ones whose
  probe succeeds). The sysfs file prints them space-separated and is empty when
  `reset_methods[0] == 0` (`drivers/pci/pci-sysfs.c:1608-1628`). On this host
  `/sys/bus/pci/devices/0000:02:00.0/reset_method` is empty (0 bytes): no reset method was
  accepted for the card.
- With no method, `__pci_reset_function_locked` returns `-ENOTTY`
  (`drivers/pci/pci.c:5139-5162`; the `if (!m) return -ENOTTY;` at the top of the loop), and
  `pci_reset_supported(dev)` is `dev->reset_methods[0] != 0` (`drivers/pci/pci.c:99`, used by
  `pci_reset_function` at `drivers/pci/pci.c:5226-5252`). `vfio_pci_core_enable` runs
  `pci_try_reset_function(pdev)` and sets `vdev->reset_works = !ret`
  (`drivers/vfio/pci/vfio_pci_core.c:607-615`), so `reset_works` is false; the kernel does not
  advertise `VFIO_DEVICE_FLAGS_RESET` (`drivers/vfio/pci/vfio_pci_core.c:1090-1092`) and QEMU
  reads `vbasedev->reset_works = !!(info->flags & VFIO_DEVICE_FLAGS_RESET)`
  (`hw/vfio/device.c:488`).
- The XP launcher attaches the card as
  `vfio-pci,host=02:00.0,id=radeon290x,bus=pci.0,addr=0x4,romfile=...,x-vga=on`
  (`run-driver.sh:129`): no `x-no-bus-reset`, no `x-radeon-sysfs-reset`, no
  `x-radeon-force-config-reset`, no `x-radeon-smc-firmware` (those properties are the
  experiment switches; the linux-reference launcher sets the firmware one,
  `run-linux-reference.sh:138`).

## 5. The wake reset on this card, by rung

On `RESET_TYPE_WAKEUP`, `vfio_pci_reset` runs first with `reset_works=false` and
`vdev->resetfn = vfio_radeon_reset`:

- `vfio_radeon_reset` (`hw/vfio/pci-quirks.c:1519-1623`) computes
  `vfio_radeon_reset_action(reset_works && !sysfs_reset, false, false)`
  (`hw/vfio/pci-quirks.c:1531-1533`; decision table `hw/vfio/vfio-radeon-reset.h:23-34`). With
  `reset_works=false` and `sysfs_reset=false` it is not `DEFER` (only `DEFER` returns `-ENODEV`
  and would leave the rest to the later rungs, lines 1534-1537); it continues.
- It writes `PCI_COMMAND = MEMORY` (line 1540), probes the SMC by the BAR5 pair 0x200/0x204
  (`vfio_radeon_smc_is_running`, `hw/vfio/pci-quirks.c:1253-1270`: write `0x80000004` read
  clock, write `0x80000370` read PC; the `0x20100 <= pc` and clock-on test is
  `vfio_radeon_smc_running`, `hw/vfio/vfio-radeon-reset.h:36-39`), and computes the action
  again (`hw/vfio/pci-quirks.c:1548-1551`).
  - If the SMC is **stopped** (clock off / PC below 0x20100: e.g. a guest S3 whose driver put the
    card in D3/BACO) and `x-radeon-force-config-reset` is off (it is), the action is
    `NO_SMC`: `ret = -EINVAL` and it returns at `hw/vfio/pci-quirks.c:1552-1556`. Back in
    `vfio_pci_reset`, the test `if (vdev->resetfn && !vdev->resetfn(vdev))` is false because the
    return is non-zero, so the quirk rung is **not** taken (`hw/vfio/pci.c:3789-3792`).
  - If the SMC is **running** the action is `CONFIG`: the config reset magic is written (`0x7c` =
    `0x39d5e86b`, `hw/vfio/pci-quirks.c:1447-1454, 1567-1575`) either through the sysfs config
    file (only with `x-radeon-sysfs-reset`) or through `vfio_pci_write_config`, which the comment
    at `1444-1448` records is dropped by the host's vfio-pci while reporting success; the quirk
    returns 0, the `"quirk"` rung is taken and `goto post_reset` skips the later rungs.
- After a failed quirk (`NO_SMC`), the fall-through continues with `reset_works=false`: the
  `VFIO_DEVICE_RESET` device rung is skipped (`hw/vfio/pci.c:3794-3799`); then
  - with `x-no-bus-reset` set it records `"bus-skipped"` and skips the bus reset
    (`hw/vfio/pci.c:3803-3806`);
  - **without `x-no-bus-reset` (the XP launcher passes none) it calls `vfio_pci_hot_reset_one`**
    (`hw/vfio/pci.c:3807-3811`) -> `vfio_pci_hot_reset(..., single=true)`
    (`hw/vfio/pci.c:2905-2908, 2928-2931`) -> `VFIO_DEVICE_PCI_HOT_RESET`
    (`hw/vfio/container-legacy.c:1115-1133`, `hw/vfio/iommufd.c:923-929`): a **bus/hot reset**.
    The single-device call does proceed to the ioctl even though the audio function is not vfio
    owned: the loop over dependent devices only fails `single` when another *realized VFIO*
    dependent device is present (`hw/vfio/container-legacy.c:1084-1087`,
    `hw/vfio/iommufd.c:905-908`);
  - the PM rung is skipped because `reset_works` is false (`hw/vfio/pci.c:3813-3818`).
- The global `vfio_device_reset_handler` does not issue its hot reset on this topology:
  `needs_reset` is true because `!reset_works`, but `single=false` with no other realized VFIO
  dependent device returns `-EINVAL` without the ioctl. If `0000:02:00.1` were ever bound
  to vfio-pci as well, it would issue `VFIO_DEVICE_PCI_HOT_RESET` on every wake reset.

## 6. Finding for dc

A guest S3 entry and wake with the SMC stopped and the launcher's current properties reaches
`vfio_pci_hot_reset_one` and issues `VFIO_DEVICE_PCI_HOT_RESET` on `0000:02:00.0` - the bus/hot
reset the protocol forbids on this card (AGENTS.md "Project specifics"; `call/0042`, `call/0043`).
The SMC-running path is also not safe by the quirk's own comment: without `x-radeon-sysfs-reset`
the config magic goes through `vfio_pci_write_config`, which the comment
(`hw/vfio/pci-quirks.c:1447-1448`) says the host's vfio-pci drops while reporting success.

Proposed call (for dc, not taken here): until a protocol call decides, the XP launcher should
pass `x-no-bus-reset=on` on the vfio device (turning the fall-through into `"bus-skipped"`), and
no guest sleep test is proposed while S3 can reach the reset path; if a wake reset is wanted
later, the call names the rung (`quirk` with `x-radeon-sysfs-reset`, or `bus-skipped` with the
reset left to the guest driver's own wake path).

The launcher now carries `-global PIIX4_PM.disable_s3=1` (pc) / `-global ICH9-LPC.disable_s3=1`
(q35) and refuses `ALLOW_GUEST_S3` (see `tests/test_launcher_refuses_s3.py`); that hides S3 from
the firmware but, as the ACPI reading above says, does not by itself prevent a guest write of
PM1_CNT S3 from reaching `qemu_system_suspend_request()`.
