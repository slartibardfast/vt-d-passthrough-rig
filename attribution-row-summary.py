#!/usr/bin/env python3
"""attribution-row-summary.py - the attribution row's tally and its registered Fisher test.

Reads the committed order and the per-row judgements (row-N.judged; row 1's valid rerun is
row-1.rerun.judged), then reports each arm's judged boots, the guard-never-armed flags, and the
one-sided Fisher exact p-value against bare for each arm. The superset-against-bare row is the
registered decision; the item arms' p-values are recorded as the registration says.

Usage: attribution-row-summary.py [--evidence DIR] [--order FILE] [--alpha 0.05] [--out FILE]
"""
import argparse
import json
import math
import os
import sys

RIG = os.path.dirname(os.path.abspath(__file__))
DEFAULT_EVIDENCE = os.path.join(RIG, "work", "evidence", "attribution-20261215")
DEFAULT_ORDER = os.path.join(RIG, "..", "..", "..", "plan", "0012-xp-miniport-start-hang",
                             "attribution-order.tsv")
ARMS = ("bare", "r1", "r2", "r3", "superset")
TARGETS = {"bare": 20, "r1": 10, "r2": 10, "r3": 10, "superset": 30}


def judgement_path(evidence, row):
    if row == "1":
        rerun = os.path.join(evidence, "row-1.rerun.judged")
        if os.path.exists(rerun):
            return rerun
    return os.path.join(evidence, "row-%s.judged" % row)


def fisher_one_sided_less(a_hangs, a_n, b_hangs, b_n):
    """P(K <= a_hangs) for K ~ Hypergeometric(a_n+b_n, a_hangs+b_hangs, a_n)."""
    total = a_n + b_n
    hangs = a_hangs + b_hangs
    if total == 0 or a_n == 0:
        return 1.0
    denom = math.comb(total, a_n)
    num = 0
    for k in range(0, a_hangs + 1):
        if 0 <= k <= a_n and 0 <= hangs - k <= b_n and 0 <= a_n - k <= total - hangs:
            num += math.comb(hangs, k) * math.comb(total - hangs, a_n - k)
    return num / denom


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--evidence", default=DEFAULT_EVIDENCE)
    ap.add_argument("--order", default=DEFAULT_ORDER)
    ap.add_argument("--alpha", type=float, default=0.05)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv[1:])
    if not os.path.isdir(a.evidence):
        print("input error: %s is not a directory" % a.evidence, file=sys.stderr)
        return 2
    if not os.path.isfile(a.order):
        print("input error: %s is not a file" % a.order, file=sys.stderr)
        return 2

    arms = {name: {"valid": 0, "pass": 0, "hang": 0, "target": TARGETS[name],
                   "guard_never_armed": 0} for name in ARMS}
    rows_done = 0
    order = []
    for line in open(a.order).read().splitlines()[1:]:
        if not line.strip():
            continue
        row, arm, in_arm = line.split("\t")
        order.append((row, arm))
        path = judgement_path(a.evidence, row)
        if not os.path.exists(path):
            continue
        doc = json.load(open(path))
        rows_done += 1
        if doc.get("outcome") in ("PASS", "HANG"):
            arms[arm]["valid"] += 1
            arms[arm][doc["outcome"].lower()] += 1
            if "guard-never-armed" in (doc.get("flags") or []):
                arms[arm]["guard_never_armed"] += 1
        arms[arm]["rows_seen"] = arms[arm].get("rows_seen", 0) + 1

    summary = {"rows_judged": rows_done, "rows_total": len(order), "alpha": a.alpha, "arms": arms,
               "fisher": {}}
    bare = arms["bare"]
    for name in ARMS:
        arm = arms[name]
        if name == "bare":
            continue
        if bare["valid"] and arm["valid"]:
            p = fisher_one_sided_less(arm["hang"], arm["valid"], bare["hang"], bare["valid"])
        else:
            p = None
        summary["fisher"][name + "_vs_bare"] = {
            "p_one_sided": p,
            "reduction": (p is not None and p <= a.alpha and arm["hang"] < bare["hang"]),
        }
    summary["complete"] = all(arms[name]["valid"] >= TARGETS[name] for name in ARMS)
    text = json.dumps(summary, indent=1, sort_keys=True)
    print(text)
    if a.out:
        open(a.out, "w").write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
