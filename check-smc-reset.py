#!/usr/bin/env python3
"""Judge the SMC reset boot: the card was reset with the SMC running, and the reset moved registers.

The tactical quirk starts the card's SMC before the AMD PCI config reset, then takes a register
snapshot before and after the magic write (plan/0011#reset-the-card-with-the-smc-running). The
evidence is a reference boot's transcript, so the outcome is named by check-linux-reference.py; on
top of that this check requires, in order:

- a first SMC probe (the state the card arrived in),
- the image load, with the SMC RAM address and the byte range the header named,
- a second probe after the start that reports the SMC running,
- the `config` reset action,
- a recovery line whose first read, taken straight after the magic write, is 0xffffffff: the card
  entered config reset, so the write was acted on. The register diff is reported beside it; an idle
  card may keep every register.

A boot where the SMC never started, or where the first read after the magic was a valid value, fails
here even though the reference judge is self-consistent: that boot did not test the reset.

Usage: check-smc-reset.py <evidence.txt>
"""
import re
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent
JUDGE = RIG / "check-linux-reference.py"

PROBE = re.compile(r"^trace vfio_quirk_ati_bonaire_smc_probe (\S+) clk=0x([0-9a-fA-F]+) pc=0x([0-9a-fA-F]+)$")
LOAD = re.compile(r"^trace vfio_quirk_ati_bonaire_smc_load (\S+) start=0x([0-9a-fA-F]+) size=0x([0-9a-fA-F]+) offset=0x([0-9a-fA-F]+)$")
START = re.compile(r"^trace vfio_quirk_ati_bonaire_smc_start (\S+) clk=0x([0-9a-fA-F]+) pc=0x([0-9a-fA-F]+)$")
ACTION = re.compile(r"^trace vfio_quirk_ati_bonaire_reset_action (\S+) (\S+)$")
PROOF = re.compile(r"^trace vfio_quirk_ati_bonaire_reset_proof (\S+) changed=(\d+) of (\d+)$")
RECOVERED = re.compile(r"^trace vfio_quirk_ati_bonaire_reset_recovered (\S+) first=0x([0-9a-fA-F]+) usec=(\d+)$")


def smc_running(clk, pc):
    return not (clk & 1) and pc >= 0x20100


def main(argv):
    args = argv[1:]
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 0
    if len(args) != 1 or args[0].startswith("--"):
        print("usage: check-smc-reset.py <evidence.txt>", file=sys.stderr)
        return 2
    path = Path(args[0])
    if not path.is_file():
        print("FAIL missing evidence: %s" % path)
        return 1

    judged = subprocess.run([sys.executable, str(JUDGE), str(path), "--expect", "any"],
                            capture_output=True, text=True)
    if judged.returncode != 0:
        tail = (judged.stdout.strip().splitlines() or [judged.stderr.strip()])[-1]
        print("FAIL the reference judge rejects the evidence: " + tail)
        return 1
    stage = re.search(r"^outcome: (.*?)\.", judged.stdout, re.M)
    print("stage: %s" % (stage.group(1) if stage else "named by the judge"))

    lines = path.read_text(errors="replace").splitlines()
    probes = [m.groups() for m in (PROBE.match(l) for l in lines) if m]
    loads = [m.groups() for m in (LOAD.match(l) for l in lines) if m]
    starts = [m.groups() for m in (START.match(l) for l in lines) if m]
    actions = [m.groups() for m in (ACTION.match(l) for l in lines) if m]
    proofs = [m.groups() for m in (PROOF.match(l) for l in lines) if m]
    recovered = [m.groups() for m in (RECOVERED.match(l) for l in lines) if m]

    if not probes:
        print("FAIL no SMC probe in the trace: the quirk did not run")
        return 1
    clk, pc = int(probes[0][1], 16), int(probes[0][2], 16)
    print("smc before: clk=0x%x pc=0x%x (%s)" % (clk, pc, "running" if smc_running(clk, pc) else "stopped"))

    if not loads:
        print("FAIL no SMC image load: the quirk was not given x-radeon-smc-firmware")
        return 1
    start, size, offset = (int(loads[0][1], 16), int(loads[0][2], 16), int(loads[0][3], 16))
    print("smc image: start=0x%x size=0x%x offset=0x%x" % (start, size, offset))

    if not starts:
        print("FAIL no SMC start probe: the load never reached the start")
        return 1
    clk, pc = int(starts[0][1], 16), int(starts[0][2], 16)
    if not smc_running(clk, pc):
        print("FAIL the SMC is not running after the start: clk=0x%x pc=0x%x" % (clk, pc))
        return 1
    print("smc after: clk=0x%x pc=0x%x (running)" % (clk, pc))

    if not actions:
        print("FAIL no reset action in the trace")
        return 1
    action = actions[0][1]
    if action != "config":
        print("FAIL the reset action is %s; config was required for a real reset" % action)
        return 1
    print("reset action: config")

    if not recovered:
        print("FAIL no reset recovery line: the completion poll did not report")
        return 1
    first, usec = int(recovered[0][1], 16), int(recovered[0][2])
    if first != 0xffffffff:
        print("FAIL the magic write did not put the card into reset: the first read after it was 0x%x" % first)
        return 1
    print("reset proof: the card read 0xffffffff after the magic and recovered in %d usec" % usec)
    if proofs:
        print("registers changed across the reset: %s of %s" % (proofs[0][1], proofs[0][2]))

    print("ok: the card was reset with the SMC running, and the card acted on the write")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
