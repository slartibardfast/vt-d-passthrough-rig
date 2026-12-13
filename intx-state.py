#!/usr/bin/env python3
"""The card's interrupt state, from the real device and the host's counters.

The H-int witnesses (plan/0012) need the device's own interrupt configuration, not the view
vfio gives the guest, and the host's delivery count for the VFIO INTx line:

- `COMMAND` bit 10, the INTx disable bit, read from config space at 0x04;
- `STATUS` bit 3, the interrupt status bit, read at 0x06;
- the MSI capability's message-control enable bit;
- the VFIO INTx count from /proc/interrupts.

The config space comes through sysfs (`/sys/bus/pci/devices/<bdf>/config`), which is the
device's own space while it is bound to vfio-pci, so the guest's emulated view cannot stand in
for it.

Usage: intx-state.py [--device BDF] [--sysfs-root DIR] [--interrupts FILE] [--label L] [--out FILE]
"""
import argparse
import json
import os
import sys
import time


def u16(b, off):
    return b[off] | (b[off + 1] << 8)


def capabilities(b):
    """(id, offset) for each capability, walked from the status bit and the cap pointer."""
    if len(b) < 0x35 or not (u16(b, 0x06) & 0x10):
        return []
    out, ptr, seen = [], b[0x34] & 0xFC, set()
    while ptr and ptr not in seen and ptr + 2 <= len(b) and len(out) < 48:
        seen.add(ptr)
        out.append((b[ptr], ptr))
        nxt = b[ptr + 1] & 0xFC
        if nxt == 0 or nxt <= ptr:
            break
        ptr = nxt
    return out


def config_state(b):
    msi = {}
    pm = {"present": False}
    pcie = {"present": False}
    for cid, off in capabilities(b):
        if cid == 0x05 and off + 4 <= len(b) and not msi:
            ctl = u16(b, off + 2)
            msi = {"cap_offset": off, "message_control": "0x%04x" % ctl,
                   "enable": bool(ctl & 0x0001)}
        elif cid == 0x01 and off + 6 <= len(b):
            csr = u16(b, off + 4)
            pm = {"present": True, "cap_offset": off, "pmcsr": "0x%04x" % csr,
                  "power_state": csr & 0x3}
        elif cid == 0x10 and off + 0x14 <= len(b):
            pcie = {"present": True, "cap_offset": off,
                    "devctl": "0x%04x" % u16(b, off + 8),
                    "lnkctl": "0x%04x" % u16(b, off + 0x10),
                    "lnksta": "0x%04x" % u16(b, off + 0x12)}
    command = u16(b, 0x04)
    status = u16(b, 0x06)
    return {"command": "0x%04x" % command, "intx_disable": bool(command & 0x0400),
            "status": "0x%04x" % status, "interrupt_status": bool(status & 0x0008),
            "msi": msi or {"present": False}, "pm": pm, "pcie": pcie}


def intx_count(device, path):
    want = "vfio-intx(%s)" % device
    try:
        lines = open(path, errors="replace").read().splitlines()
    except OSError:
        return {"name": want, "present": None, "count": None, "reason": "no %s" % path}
    for line in lines:
        if want in line:
            head, _, tail = line.partition(":")
            irq = None
            for tok in head.split():
                if tok.isdigit():
                    irq = int(tok)
            counts = []
            for tok in tail.split():
                if tok.isdigit():
                    counts.append(int(tok))
                else:
                    break
            return {"name": want, "present": True, "irq": irq, "count": sum(counts),
                    "counts": counts}
    return {"name": want, "present": False, "count": 0}


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="0000:02:00.0")
    ap.add_argument("--sysfs-root", default="")
    ap.add_argument("--interrupts", default="/proc/interrupts")
    ap.add_argument("--count-only", action="store_true")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    base = (a.sysfs_root.rstrip("/") + "/bus/pci/devices/" + a.device) if a.sysfs_root \
        else "/sys/bus/pci/devices/" + a.device
    out = {"time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "device": a.device, "label": a.label}
    if a.count_only:
        # The mid-boot sample reads only the host's counter, and the config space is read before
        # the boot and at a timeout, as the registration says. The first reason given for this,
        # that a mid-boot config read wedged the XP boot on 2026-12-11, was disproved: a count-only
        # boot failed the same way, and the fault was the launcher's broken environment prefix
        # (f934928, plan/0012). No mid-boot read has been shown to harm a boot. The rule stays
        # because the registration fixed it, not because a read is known to wedge the guest.
        out["config"] = {"skipped": "count-only"}
    else:
        try:
            raw = open(os.path.join(base, "config"), "rb").read(256)
        except OSError as e:
            out["config"] = {"present": False, "reason": str(e)}
        else:
            out["config"] = {"present": True, "bytes": len(raw)}
            out["config"].update(config_state(raw))
    out["intx"] = intx_count(a.device, a.interrupts)
    text = json.dumps(out, sort_keys=True)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
