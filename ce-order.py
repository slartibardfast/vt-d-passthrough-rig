#!/usr/bin/env python3
"""The C-E row's order, fixed by seed before the first boot (plan/0012).

Usage: ce-order.py <outdir> [seed]

Writes seed.txt (the seed) and order.tsv (one row tag per line, ce-<NN>-<kind>-<ending> in
the seeded order: twenty amdgpu-clean, twenty amdgpu-killed, twenty xp-clean, twenty
xp-killed). The order is fixed once: a second run against a directory that already holds an
order.tsv refuses, so the shuffle can never be rerun after data exists.
"""
import os
import random
import sys


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: ce-order.py <outdir> [seed]")
    outdir = argv[1]
    seed = int(argv[2]) if len(argv) > 2 else 20261213
    os.makedirs(outdir, exist_ok=True)
    order_path = os.path.join(outdir, "order.tsv")
    if os.path.exists(order_path):
        raise SystemExit("the order is already fixed at %s; it is never reshuffled" % order_path)
    rows = ([("amdgpu", "clean")] * 20 + [("amdgpu", "killed")] * 20
            + [("xp", "clean")] * 20 + [("xp", "killed")] * 20)
    random.Random(seed).shuffle(rows)
    with open(os.path.join(outdir, "seed.txt"), "w") as f:
        f.write("%d\n" % seed)
    with open(order_path, "w") as f:
        for i, (kind, ending) in enumerate(rows):
            f.write("ce-%02d-%s-%s\n" % (i + 1, kind, ending))
    print("seed %d, %d rows, order at %s" % (seed, len(rows), order_path))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
