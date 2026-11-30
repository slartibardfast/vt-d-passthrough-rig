#!/usr/bin/env python3
"""Judge the first-divergence record: the quotes resolve, and the delta names its test.

The record (work/init-divergence.md) names the point where the passing and the failing runs first
differ, the hypothesis that point selects, and the one delta the next task tests
(plan/0011#find-the-first-divergence, call/0027). This check requires each quoted line in its named
evidence file, the ring-test divergence, a hypothesis, and a delta that names what the next boot
changes. A record that quotes evidence its file lacks, or that names no testable delta, fails here.

Usage: check-init-divergence.py <record.md>
"""
import sys
from pathlib import Path

SOURCES = {
    "host-amdgpu": "work/evidence/host-amdgpu-control.txt",
    "host-radeon": "work/evidence/host-cp-control.txt",
    "guest": "work/evidence/linux-reference-amdgpu-baseline.txt",
}
REQUIRED = ("divergence", "host-amdgpu", "host-radeon", "guest", "hypothesis", "delta")


def main(argv):
    args = argv[1:]
    root = Path(".")
    if "--root" in args:
        i = args.index("--root")
        root = Path(args[i + 1])
        del args[i:i + 2]
    if len(args) != 1 or args[0].startswith("--"):
        print("usage: check-init-divergence.py <record.md> [--root DIR]", file=sys.stderr)
        return 2
    record = Path(args[0])
    if not record.is_file():
        print("FAIL missing record: %s" % record)
        return 1
    fields = {}
    for raw in record.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, rest = line.partition(" ")
        if key in REQUIRED:
            fields[key] = rest
    missing = [k for k in REQUIRED if not fields.get(k)]
    if missing:
        print("FAIL the record has no %s line" % ", ".join(missing))
        return 1
    if not fields["divergence"].startswith("ring-test"):
        print("FAIL the divergence must name the ring-test point, got: %s" % fields["divergence"][:100])
        return 1
    for side in ("host-amdgpu", "host-radeon", "guest"):
        source = root / SOURCES[side]
        if not source.is_file():
            print("FAIL the %s evidence is missing: %s" % (side, source))
            return 1
        if fields[side] not in source.read_text(errors="replace"):
            print("FAIL the %s quote is not in its evidence: %s" % (side, fields[side][:100]))
            return 1
        print("%-12s %s" % (side, fields[side][:100]))
    delta = fields["delta"].lower()
    if "smc" not in delta or ("running" not in delta and "start" not in delta):
        print("FAIL the delta does not name the testable change (start the SMC and leave it running)")
        return 1
    print("hypothesis: %s" % fields["hypothesis"][:160])
    print("delta: %s" % fields["delta"][:160])
    print("ok: the first divergence is named, its quotes resolve, and the next delta is testable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
