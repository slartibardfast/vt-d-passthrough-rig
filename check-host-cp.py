#!/usr/bin/env python3
"""Judge the host CP control: does radeon's CP work on the card outside the VM?

The evidence is host-cp-control.sh's transcript. The check requires that the card started on
vfio-pci, that radeon was loaded with cik_support=1, that radeon bound to the card (judged by the
driver the state reports, not by the sysfs write's return code), and that the restore put the
card back on vfio-pci. Then it names the outcome the journal shows:

- working: radeon's IB ring tests succeeded, or the driver initialized, and no ring test failed;
- wedge: radeon's ring test failure is in the log;
- anything else fails, because a log that shows neither does not answer the question.

Usage: check-host-cp.py <evidence.txt>
"""
import re
import sys


def main(argv):
    if len(argv) != 2:
        print("usage: check-host-cp.py <evidence.txt>", file=sys.stderr)
        return 2
    text = open(argv[1], "rb").read().decode("utf-8", "replace")
    ok = True
    for needle, why in (("driver before: vfio-pci", "the card did not start on vfio-pci"),
                        ("radeon loaded with cik_support=1", "radeon was not loaded with the CIK parameter")):
        if needle not in text:
            print("FAIL %s (%s)" % (why, needle))
            ok = False
    if not re.search(r"^driver now: radeon$", text, re.M):
        print("FAIL radeon never held the card")
        ok = False
    # The last state line is the restore's; it must name vfio-pci.
    states = re.findall(r"^driver now: (\S*)$", text, re.M)
    if not states or states[-1] != "vfio-pci":
        print("FAIL the card was not restored to vfio-pci (last state: %s)" % (states[-1] if states else "none"))
        ok = False
    if not ok:
        return 1
    failed = [l for l in text.splitlines() if "ring 0 test failed" in l or "ib ring test failed" in l]
    good = [l for l in text.splitlines() if re.search(r"ib test on ring \d+ succeeded", l)]
    init = [l for l in text.splitlines() if "Initialized radeon" in l]
    if failed:
        print("outcome: wedge on the host too")
        for l in failed:
            print("  " + l.strip())
    elif good or init:
        print("outcome: working on the host")
        for l in (good + init)[:8]:
            print("  " + l.strip())
    else:
        print("FAIL the log shows neither a ring test result nor radeon's device lines")
        return 1
    print("ok: the host control is answered and the card is back on vfio-pci")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
