#!/usr/bin/env python3
"""Compare the failure stage across boots that differ in their QEMU binary.

The stage is the judge's name for the outcome (`wedge reproduced`, `stalled`, `working`). On this
card the stage moved with the binary and with the machine (plan/0011), so a stage is only readable
beside the binary that produced it. Each evidence file is judged by check-linux-reference.py and
must carry the `qemu-sha256` line the launcher writes; one line per file names the binary and the
stage, then one line says whether the stage is shared or differs. The campaign records the reading
and the check refuses an evidence file that cannot name its binary.

Usage: check-build-stage.py <evidence> <evidence> [...]
"""
import re
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent
JUDGE = RIG / "check-linux-reference.py"


def stage(path):
    p = Path(path)
    if not p.is_file():
        return None, "missing"
    judged = subprocess.run([sys.executable, str(JUDGE), str(p), "--expect", "any"],
                            capture_output=True, text=True)
    if judged.returncode != 0:
        tail = (judged.stdout.strip().splitlines() or [judged.stderr.strip()] or ["no output"])[-1]
        return None, "the judge rejects it: " + tail
    m = re.search(r"^outcome: (.*?)\.", judged.stdout, re.M)
    if not m:
        return None, "the judge names no outcome"
    digest = re.search(r"^qemu-sha256 ([0-9a-f]{64})$", p.read_text(errors="replace"), re.M)
    if not digest:
        return None, "no qemu-sha256 line (a stage without its binary does not count)"
    return (digest.group(1), m.group(1)), None


def main(argv):
    files = argv[1:]
    if len(files) < 2:
        print("usage: check-build-stage.py <evidence> <evidence> [...]", file=sys.stderr)
        return 2
    rows = []
    for f in files:
        got, error = stage(f)
        if error:
            print("FAIL %s: %s" % (f, error))
            return 1
        rows.append(got)
        print("%s: binary %s stage %s" % (Path(f).name, got[0][:8], got[1]))
    stages = {stage_name for _, stage_name in rows}
    digests = {digest for digest, _ in rows}
    if len(stages) > 1:
        print("the stage differs across the binaries on this shape")
    elif len(digests) > 1:
        print("the stage is shared across %d binaries on this shape" % len(digests))
    else:
        print("the files name one binary; nothing is compared")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
