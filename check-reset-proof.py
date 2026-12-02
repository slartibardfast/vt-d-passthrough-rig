#!/usr/bin/env python3
"""Judge whether a reset reached the card, and whether it returned the card to a known state.

Tactical patch 0006 writes the AMD config reset magic through the host's config file, which
vfio-pci does not filter, and traces the write and the first BAR 5 read after it
(plan/0011#prove-a-reset-reaches-the-card). The reset proves when:

- the write returned four bytes,
- the first read after it was 0xffffffff and a later one recovered: the card entered reset,
- the boot reached the stage the reference boot reached: `no-guest` when SeaBIOS stopped before
  the kernel, `ring-failed` when the driver logged a ring test failure, `ring-passed` when the
  driver initialized past the ring tests.

Usage: check-reset-proof.py <reset-evidence.txt> <reference-evidence.txt>
"""
import re
import sys
from pathlib import Path

WRITE = re.compile(r"^trace vfio_quirk_ati_bonaire_reset_write (\S+) (\S+) ret=(-?\d+) errno=(\d+)$")
RECOVERED = re.compile(r"^trace vfio_quirk_ati_bonaire_reset_recovered (\S+) first=0x([0-9a-fA-F]+) usec=(\d+)$")
TIMEOUT = re.compile(r"^trace vfio_quirk_ati_bonaire_reset_timeout (\S+)$")
RING_FAILED = re.compile(r"ring (gfx )?test failed")


def stage(path):
    """How far the guest got: no kernel, a failed ring test, or past the ring tests."""
    lines = Path(path).read_text(errors="replace").splitlines()
    if not any(l.startswith("guest dmesg") for l in lines):
        return "no-guest"
    if any(l.startswith("guest dmesg") and RING_FAILED.search(l) for l in lines):
        return "ring-failed"
    return "ring-passed"


def main(argv):
    args = argv[1:]
    if len(args) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    reset, reference = (Path(a) for a in args)
    for p in (reset, reference):
        if not p.is_file():
            print("FAIL missing evidence: %s" % p)
            return 1
    lines = reset.read_text(errors="replace").splitlines()
    writes = [m for l in lines if (m := WRITE.match(l))]
    if not writes:
        print("FAIL no host config write is traced; patch 0006 did not run")
        return 1
    for m in writes:
        print("write %s ret=%s errno=%s" % (m.group(2), m.group(3), m.group(4)))
    if any(int(m.group(3)) != 4 for m in writes):
        print("FAIL the host config write did not reach the card")
        return 1
    recovered = [m for l in lines if (m := RECOVERED.match(l))]
    if any(TIMEOUT.match(l) for l in lines) or not recovered:
        print("FAIL the card never left reset after the write")
        return 1
    first = int(recovered[0].group(2), 16)
    print("first read after the write: 0x%08x, recovered after %s us" % (first, recovered[0].group(3)))
    if first != 0xFFFFFFFF:
        print("FAIL the first read after the write was valid: the card did not enter reset")
        return 1
    got, want = stage(reset), stage(reference)
    print("stage: reset boot %s, reference boot %s" % (got, want))
    if got != want:
        print("FAIL the reset boot stopped at another stage than the reference boot")
        return 1
    print("ok: the reset reached the card and the boot reached the reference stage")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
