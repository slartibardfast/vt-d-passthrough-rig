#!/usr/bin/env python3
"""Compare the card's configuration space as the guest and the host read it (plan/0010).

The evidence carries the guest's 256-byte dump from its own report (`guestcfg <hex>`) and the host's
read taken at the hold (`hostcfg <hex>`). Every differing dword is printed, with a plain name for the
offsets the driver's init consumes. The differences are the finding, so the check exits 0 when both
dumps are present and 1 when either side is missing or short.

Usage: diff-config-space.py EVIDENCE
"""
import sys

NAMES = {
    0x00: "vendor/device", 0x04: "command/status", 0x08: "revision/class",
    0x0c: "cache line/header", 0x10: "BAR0", 0x14: "BAR1", 0x18: "BAR2", 0x1c: "BAR3",
    0x20: "BAR4", 0x24: "BAR5", 0x28: "cardbus", 0x2c: "subsystem ids", 0x30: "ROM BAR",
    0x34: "capability list", 0x3c: "interrupt line/pin", 0x3e: "bridge control",
    0x40: "capability 0x40", 0x50: "capability 0x50", 0x70: "capability 0x70",
    0x90: "capability 0x90", 0xb0: "capability 0xb0", 0xd0: "capability 0xd0",
}


def parse(path):
    guest, host = [], []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            parts = line.split()
            if len(parts) != 2:
                continue
            if parts[0] == "guestcfg":
                guest.append(parts[1])
            elif parts[0] == "hostcfg":
                host.append(parts[1])
    return bytes.fromhex("".join(guest)), bytes.fromhex("".join(host))


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1])
        return 2
    try:
        guest, host = parse(argv[1])
    except ValueError as exc:
        print("FAIL a configuration dump is not hex: %s" % exc)
        return 1
    if len(guest) < 256 or len(host) < 256:
        side = "guest" if len(guest) < 256 else "host"
        print("FAIL the %s dump is %d bytes, need 256; the evidence does not carry both views"
              % (side, min(len(guest), len(host))))
        return 1
    print("guest %d bytes, host %d bytes" % (len(guest), len(host)))
    differing = 0
    for off in range(0, 256, 4):
        g, h = guest[off:off + 4], host[off:off + 4]
        if g != h:
            differing += 1
            print("0x%02x %-18s guest %s host %s" % (off, NAMES.get(off, ""), g.hex(), h.hex()))
    print("outcome: %d differing dword(s) in the first 256 bytes" % differing)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
