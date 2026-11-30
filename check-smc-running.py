#!/usr/bin/env python3
"""Judge the delta boot: the SMC was left running through amdgpu's ring test.

The tactical quirk starts the SMC and, with x-radeon-smc-leave-running, does not stop it after the
config reset, so the driver's GFX ring test runs with the SMC up (plan/0011#test-the-first-divergence).
The reference judge must pass on the evidence; this check requires the trace to show the SMC running
after the start and again at the end of the reset, and prints the stage the guest reached.

Usage: check-smc-running.py <evidence.txt>
"""
import re
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent
JUDGE = RIG / "check-linux-reference.py"
PROBE = re.compile(r"^trace vfio_quirk_ati_bonaire_smc_probe \S+ clk=0x(\w+) pc=0x(\w+)$")
START = re.compile(r"^trace vfio_quirk_ati_bonaire_smc_start \S+ clk=0x(\w+) pc=0x(\w+)$")
LEFT = re.compile(r"^trace vfio_quirk_ati_bonaire_smc_left \S+ clk=0x(\w+) pc=0x(\w+)$")


def running(clk, pc):
    return not (clk & 1) and pc >= 0x20100


def main(argv):
    if len(argv) != 2 or argv[1].startswith("--"):
        print("usage: check-smc-running.py <evidence.txt>", file=sys.stderr)
        return 2
    path = Path(argv[1])
    if not path.is_file():
        print("FAIL missing evidence: %s" % path)
        return 1
    judged = subprocess.run([sys.executable, str(JUDGE), str(path), "--expect", "any"],
                            capture_output=True, text=True)
    if judged.returncode != 0:
        print("FAIL the reference judge rejects the evidence")
        print((judged.stdout.strip().splitlines() or ["?"])[-1][:160])
        return 1
    stage = re.search(r"^outcome: (.*?)\.", judged.stdout, re.M)
    lines = path.read_text(errors="replace").splitlines()
    probe = next((m.groups() for m in (PROBE.match(l) for l in lines) if m), None)
    start = next((m.groups() for m in (START.match(l) for l in lines) if m), None)
    left = next((m.groups() for m in (LEFT.match(l) for l in lines) if m), None)
    if probe is None or start is None:
        print("FAIL the trace has no SMC probe and start pair: the quirk did not run")
        return 1
    print("smc before: clk=0x%s pc=0x%s" % probe)
    c, p = int(start[0], 16), int(start[1], 16)
    print("smc at the reset: clk=0x%x pc=0x%x (%s)" % (c, p, "running" if running(c, p) else "stopped"))
    if not running(c, p):
        print("FAIL the SMC was not running at the reset")
        return 1
    if left is None:
        print("FAIL no smc_left line: the quirk stopped the SMC after the reset")
        return 1
    c, p = int(left[0], 16), int(left[1], 16)
    if not running(c, p):
        print("FAIL the SMC was not running at the end of the reset: clk=0x%x pc=0x%x" % (c, p))
        return 1
    print("smc left running: clk=0x%x pc=0x%x" % (c, p))
    print("stage: %s" % (stage.group(1) if stage else "named by the judge"))
    print("ok: the SMC ran through amdgpu's ring test")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
