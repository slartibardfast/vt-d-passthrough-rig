#!/usr/bin/env python3
"""Count PowerPlay assert sites per run's kernel print log, per arm.

Every boot prints the PowerPlay library's own assert and warning lines into the KD log, keyed
by source site `<file>.c[<line>]` (`cislands_hwmgr.c[6696]`, `cislands_powertune.c[209]`,
`cislands_thermal.c[433]`, ...). The census counts each site as LINES in each run's kernel print
log - lines, not runs - and aggregates per arm, the arm read from the run's run.json (its name
field) or, failing that, the attribution order file's row-to-arm table. Every other site found is
counted alongside the known ones; nothing is filtered to a fixed list.

The kernel print log is the run's kdc-live.log, or kdc-detached.log when the detached collector
is the one the run carries; the tool names which log it read and its sha256 per run. A run with
neither log is reported as such, never silently dropped.

Output (TSV):
  run      arm  log  sha256  site  lines      one row per (run, site) found
  arm      runs site   lines                  one table per arm: lines summed across its runs

Usage: assert-census.py <run-dir>... [--order PATH]
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict

RIG = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ORDER = os.path.join(RIG, "..", "..", "..", "plan",
                             "0012-xp-miniport-start-hang", "attribution-order.tsv")

# A PowerPlay print carries a KD severity prefix before Error/Warning (e = error, z = warning, or
# none), then the component tag, then the source-site key.
SITE = re.compile(r"(?:Error|Warning)\[PP_PowerPlay\]:\s*([A-Za-z0-9_]+\.c\[\d+\])")
ARM_IN_NAME = re.compile(r"^attr-r(\d+)-([A-Za-z0-9]+)")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def kernel_print_log(run_dir):
    """The run's kernel print log: kdc-live.log if present, else kdc-detached.log, else None."""
    for name in ("kdc-live.log", "kdc-detached.log"):
        path = os.path.join(run_dir, name)
        if os.path.isfile(path):
            return name, path
    return None, None


def parse_sites(text):
    """Count each PowerPlay site key as lines."""
    counts = Counter()
    for line in text.splitlines():
        m = SITE.search(line)
        if m:
            counts[m.group(1)] += 1
    return counts


def read_order(path):
    """The attribution order file's row -> arm map (columns: row, arm, in_arm)."""
    rows = {}
    if not path or not os.path.isfile(path):
        return rows
    with open(path) as f:
        header = f.readline().rstrip("\n").split("\t")
        if "row" not in header or "arm" not in header:
            return rows
        ri, ai = header.index("row"), header.index("arm")
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) > max(ri, ai):
                rows[parts[ri]] = parts[ai]
    return rows


def arm_of(run_dir, order_rows):
    rj = os.path.join(run_dir, "run.json")
    run_json = {}
    if os.path.isfile(rj):
        try:
            run_json = json.load(open(rj))
        except Exception:
            run_json = {}
    arm = run_json.get("arm")
    if arm:
        return arm
    name = run_json.get("name") or os.path.basename(os.path.normpath(run_dir))
    m = ARM_IN_NAME.match(name)
    if m:
        return m.group(2)
    m = re.match(r"^attr-r(\d+)-", os.path.basename(os.path.normpath(run_dir)))
    if m and m.group(1) in order_rows:
        return order_rows[m.group(1)]
    return "unknown"


def census(run_dirs, order_path=None):
    """Return (runs, arms): per-run rows and per-arm tables."""
    order_rows = read_order(order_path or DEFAULT_ORDER)
    runs = []
    arms = defaultdict(lambda: {"runs": 0, "sites": Counter()})
    for run_dir in run_dirs:
        run_dir = os.path.normpath(run_dir)
        run = os.path.basename(run_dir)
        arm = arm_of(run_dir, order_rows)
        log_name, log_path = kernel_print_log(run_dir)
        sites = Counter()
        digest = ""
        if log_path:
            with open(log_path, "rb") as f:
                digest = sha256_file(log_path)
                sites = parse_sites(f.read().decode("latin-1", errors="replace"))
        runs.append({"run": run, "arm": arm, "log": log_name, "sha256": digest,
                     "sites": sites})
        arms[arm]["runs"] += 1
        arms[arm]["sites"].update(sites)
    return runs, arms


def render(runs, arms):
    out = ["# run\tarm\tlog\tsha256\tsite\tlines"]
    for r in runs:
        if r["sites"]:
            for site, lines in sorted(r["sites"].items(), key=lambda kv: (-kv[1], kv[0])):
                out.append("%s\t%s\t%s\t%s\t%s\t%d"
                           % (r["run"], r["arm"], r["log"] or "-", r["sha256"] or "-",
                              site, lines))
        else:
            out.append("%s\t%s\t%s\t%s\t%s\t%d"
                       % (r["run"], r["arm"], r["log"] or "-", r["sha256"] or "-", "-", 0))
    for arm in sorted(arms):
        out.append("")
        out.append("# arm %s\t%s runs" % (arm, arms[arm]["runs"]))
        out.append("site\tlines")
        for site, lines in sorted(arms[arm]["sites"].items(), key=lambda kv: (-kv[1], kv[0])):
            out.append("%s\t%d" % (site, lines))
    return "\n".join(out) + "\n"


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("run_dirs", nargs="+")
    ap.add_argument("--order", default=None)
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    for d in a.run_dirs:
        if not os.path.isdir(d):
            print("input error: %s is not a run directory" % d, file=sys.stderr)
            return 2
    runs, arms = census(a.run_dirs, a.order)
    sys.stdout.write(render(runs, arms))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
