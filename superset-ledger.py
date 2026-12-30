#!/usr/bin/env python3
"""Verify the superset ledger (plan/0012#the-outstanding-items-ledger).

The ledger is fixtures/superset/ledger.tsv, one row per open item of the superset direction, each
row naming the plan/0012 task anchor that closes it. This check fails the ledger when any row has
no closing task, a malformed anchor, a duplicate id, an unknown family or state, or when two rows
name the same item. With --plan, every anchor must exist as a `### Heading {#anchor}` in the plan
file (the host's gate passes --plan; the rig's CI runs the shape-only check so the rig stays
self-contained).

With --receipts, the host's .host-task-receipts, a row may not outlive its task: one still absent, partial or
open under a receipted closer fails, and so does one marked closed or waived before its closer has a receipt.

Usage: superset-ledger.py --verify [--plan PATH] [--receipts PATH] [--ledger PATH]
"""
import argparse, pathlib, re, sys

COLUMNS = ["id", "family", "item", "state", "closer", "note"]
FAMILIES = {"peer-documented", "peer-undocumented", "peer-verification", "base-stage-edits",
            "powerplay-assert", "powerplay", "coupling", "hang", "display", "waiver", "instrument"}
UNSETTLED = {"absent", "partial", "open"}
STATES = UNSETTLED | {"present", "closed", "waived"}
ANCHOR = re.compile(r"^plan/0012#[a-z0-9-]+$")
DEFAULT_LEDGER = pathlib.Path(__file__).resolve().parent / "fixtures/superset/ledger.tsv"


def rows(path):
    lines = path.read_text().splitlines()
    if not lines or lines[0].split("\t") != COLUMNS:
        raise SystemExit("ledger: header must be exactly %s" % "|".join(COLUMNS))
    out = []
    for n, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) != len(COLUMNS):
            raise SystemExit("ledger line %d: %d columns, want %d" % (n, len(cols), len(COLUMNS)))
        out.append((n, dict(zip(COLUMNS, cols))))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true", required=True)
    ap.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    ap.add_argument("--plan")
    ap.add_argument("--receipts")
    a = ap.parse_args()
    path = pathlib.Path(a.ledger)
    if not path.exists():
        raise SystemExit("ledger: %s does not exist" % path)
    seen_ids, seen_items, errors = set(), {}, []
    plan = pathlib.Path(a.plan).read_text() if a.plan else None
    receipted = set(re.findall(r'^\[receipt "([^"]+)"\]', pathlib.Path(a.receipts).read_text(), re.M)) \
        if a.receipts else None
    for n, r in rows(path):
        where = "line %d (%s)" % (n, r["id"])
        if not r["id"] or r["id"] in seen_ids:
            errors.append("%s: empty or duplicate id" % where)
        seen_ids.add(r["id"])
        if r["family"] not in FAMILIES:
            errors.append("%s: unknown family %r" % (where, r["family"]))
        if r["state"] not in STATES:
            errors.append("%s: unknown state %r" % (where, r["state"]))
        if not r["item"] or not r["note"]:
            errors.append("%s: item and note are required" % where)
        key = (r["family"], r["item"])
        if key in seen_items:
            errors.append("%s: duplicate item %r" % (where, r["item"][0]))
        seen_items[key] = n
        if not ANCHOR.match(r["closer"]):
            errors.append("%s: closer %r is not a plan/0012 task anchor" % (where, r["closer"]))
        elif plan is not None and ("{#%s}" % r["closer"].split("#", 1)[1]) not in plan:
            errors.append("%s: anchor %s not found in the plan" % (where, r["closer"]))
        if receipted is not None:
            if r["state"] in UNSETTLED and r["closer"] in receipted:
                errors.append("%s: stale, still %s though %s has a receipt" % (where, r["state"], r["closer"]))
            if r["state"] in ("closed", "waived") and r["closer"] not in receipted:
                errors.append("%s: marked %s, but %s has no receipt" % (where, r["state"], r["closer"]))
    if errors:
        for e in errors:
            print("ledger: FAIL:", e, file=sys.stderr)
        raise SystemExit(1)
    print("ledger: ok (%d rows, every row names a closing plan/0012 task%s)"
          % (len(rows(path)), ", anchors checked against the plan" if plan else ", shape only"))


if __name__ == "__main__":
    main()
