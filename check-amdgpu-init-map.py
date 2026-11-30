#!/usr/bin/env python3
"""Judge the amdgpu init map: every quoted line re-resolves in the evidence it names.

The map (work/evidence/amdgpu-init-map.txt) compares amdgpu's init against radeon's working host init
and against the guest's amdgpu, at the named points (plan/0011#map-the-amdgpu-init-on-both-sides,
call/0027). Each row quotes one line from one side's evidence; this check requires the quotes to be
present in those files, the six named points to be present, the ring-test row to be marked as the
divergence, and the map to name the first divergence. A map line that quotes evidence its file does
not carry fails here, so the map cannot drift from the runs it summarizes.

Usage: check-amdgpu-init-map.py <map.txt> [--root DIR]
"""
import sys
from pathlib import Path

SOURCES = {
    "host-amdgpu": "work/evidence/host-amdgpu-control.txt",
    "host-radeon": "work/evidence/host-cp-control.txt",
    "guest": "work/evidence/linux-reference-amdgpu-baseline.txt",
}
POINTS = ("block-order", "vbios-read", "gart", "ucode-version", "ring-test", "smc-state")
NOT_RECORDED = "not-recorded"


def parse(path):
    points, divergence, sources = {}, None, {}
    current = None
    for number, raw in enumerate(path.read_text(errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, rest = line.partition(" ")
        if key == "source":
            name, _, rel = rest.partition(" ")
            sources[name] = rel
        elif key == "point":
            current = {"name": rest, "line": number}
            points[rest] = current
        elif key in ("host-amdgpu", "host-radeon", "guest", "verdict"):
            if current is None:
                return None, None, None, "line %d: %s outside a point" % (number, key)
            current[key] = rest
        elif key == "first-divergence":
            divergence = (rest, number)
    return points, divergence, sources, None


def main(argv):
    args = argv[1:]
    root = Path(".")
    if "--root" in args:
        i = args.index("--root")
        root = Path(args[i + 1])
        del args[i:i + 2]
    if len(args) != 1 or args[0].startswith("--"):
        print("usage: check-amdgpu-init-map.py <map.txt> [--root DIR]", file=sys.stderr)
        return 2
    map_path = Path(args[0])
    if not map_path.is_file():
        print("FAIL missing map: %s" % map_path)
        return 1

    points, divergence, declared, error = parse(map_path)
    if error:
        print("FAIL " + error)
        return 1
    used = dict(SOURCES)
    used.update({k: v for k, v in (declared or {}).items() if k in SOURCES})
    texts = {}
    for side, rel in used.items():
        source = root / rel
        if not source.is_file():
            print("FAIL the %s evidence is missing: %s" % (side, source))
            return 1
        texts[side] = source.read_text(errors="replace")

    ok = True
    for point in POINTS:
        row = points.get(point)
        if not row:
            print("FAIL the map has no %s point" % point)
            ok = False
            continue
        values = []
        for side in ("host-amdgpu", "host-radeon", "guest"):
            value = row.get(side)
            if value is None:
                print("FAIL %s has no %s line" % (point, side))
                ok = False
                values.append("?")
                continue
            if value != NOT_RECORDED and value not in texts[side]:
                print("FAIL %s quotes a %s line its evidence does not carry: %s" % (point, side, value[:100]))
                ok = False
                values.append("bad")
                continue
            values.append("same" if value != NOT_RECORDED else "n/r")
        if not ok:
            continue
        verdict = row.get("verdict", "?")
        print("%-14s host-amdgpu %-5s host-radeon %-5s guest %-5s verdict %s"
              % (point, values[0], values[1], values[2], verdict))

    if not ok:
        return 1
    if not divergence:
        print("FAIL the map names no first divergence")
        return 1
    if not divergence[0].startswith("ring-test"):
        print("FAIL the first divergence must start with the ring-test point, got: %s" % divergence[0][:100])
        return 1
    ring = points.get("ring-test", {})
    if ring.get("verdict") != "differs":
        print("FAIL the ring-test row is not marked as the divergence")
        return 1
    print("first divergence: %s" % divergence[0])
    print("ok: the map quotes the evidence it names and names the ring test as the divergence")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
