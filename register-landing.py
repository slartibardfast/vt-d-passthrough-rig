#!/usr/bin/env python3
"""register-landing.py - do the peer's register values land on our card?
(plan/0012#the-register-landing-checks-on-hardware)

`read` takes the direct BAR5 registers in fixtures/superset/register-landing.tsv while the guest is
held. It performs reads only: no register is written and no index pair is touched, so it cannot
collide with the driver or with the sensor guard. It writes a new file and refuses an existing one.

`judge` compares a reading with the table. Three kinds of row, judged differently:

  landing    the peer read this value back with the fixed driver; every one must match
  golden     the peer's audit of AMD's golden list; applying them changed nothing measurable, so a
             difference is reported by name and does not fail the judge
  recorded   context state, or an offset the peer gave no value for: printed, never judged

Usage: register-landing.py read --out FILE
       register-landing.py judge FILE
       Exit 0 every landing row matches, 1 one does not, 2 an input error.
"""
import argparse
import csv
import datetime
import json
import os
import sys

RIG = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(RIG, "fixtures", "superset", "register-landing.tsv")
KINDS = ("landing", "golden", "recorded")


def table(path=TABLE):
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    for r in rows:
        for k in ("offset", "mask", "expected"):
            r[k] = int(r[k], 16)
        if r["kind"] not in KINDS:
            raise ValueError("%s: unknown kind %r" % (r["name"], r["kind"]))
    return rows


def take(bar, rows):
    return {r["name"]: {"offset": hex(r["offset"]), "value": "0x%08X" % bar.rd(r["offset"])}
            for r in rows}


def judge(reading, rows):
    out = []
    for r in rows:
        got = reading.get(r["name"])
        if got is None or int(got["offset"], 16) != r["offset"]:
            out.append((r, None, "missing"))
            continue
        value = int(got["value"], 16)
        same = value & r["mask"] == r["expected"] & r["mask"]
        out.append((r, value, "match" if same else "differs"))
    # A path that reads all ones everywhere is dead, not a card whose registers differ.
    values = [v for _r, v, _s in out if v is not None]
    dead = bool(values) and all(v == 0xFFFFFFFF for v in values)
    ok = not dead and all(s == "match" for r, _v, s in out if r["kind"] == "landing")
    return ok, dead, out


def main(argv):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("read").add_argument("--out", required=True)
    sub.add_parser("judge").add_argument("file")
    a = ap.parse_args(argv[1:])
    rows = table()
    if a.cmd == "read":
        if os.path.exists(a.out):
            print("refused: %s exists; a reading is written once" % a.out, file=sys.stderr)
            return 2
        sys.path.insert(0, RIG)
        import hawaii_cfg_reset
        import importlib.util
        spec = importlib.util.spec_from_file_location("guard", os.path.join(RIG, "sensor-guard.py"))
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        try:
            regs = take(guard.open_bar(), rows)
        except (OSError, hawaii_cfg_reset.Refused) as e:
            print("refused: %s" % e, file=sys.stderr)
            return 2
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(a.out, "x") as f:
            json.dump({"time_utc": stamp, "regs": regs}, f, indent=1)
        print("read %d registers into %s" % (len(regs), a.out))
        return 0
    try:
        reading = json.load(open(a.file))["regs"]
    except (OSError, ValueError, KeyError) as e:
        print("input error: %s" % e, file=sys.stderr)
        return 2
    ok, dead, out = judge(reading, rows)
    for r, value, state in out:
        got = "--------" if value is None else "0x%08X" % value
        print("%-9s %-26s %s want 0x%08X mask 0x%08X %s"
              % (r["kind"], r["name"], got, r["expected"], r["mask"],
                 state if r["kind"] != "recorded" else "(recorded)"))
    print("verdict: %s" % ("DEAD PATH" if dead else "LANDED" if ok else "NOT LANDED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
