#!/usr/bin/env python3
"""Name the host power session a reference boot ran in, and the launches before it there.

No reset reaches this card under VFIO (call/0031), so a launch inherits whatever the launches
before it in the same host session left. The session comes from the journal's boot list: the boot
whose first and last timestamp bracket the run's UTC stamp. The launches before it are the run
directories of the same boot that reached the card: every run but one QEMU refused before the
machine existed, which leaves an error on its standard output and no serial log.

Usage: check-host-session.py <evidence.txt> --launches-before N
"""
import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent
RUNS = RIG / "work" / "runs"
RUN = re.compile(r"^run (linux-reference-\d{8}T\d{6}Z)$")
STAMP = "%Y%m%dT%H%M%SZ"
BOOT = re.compile(r"^\s*-?\d+\s+[0-9a-f]+\s+(.+?) UTC (.+?) UTC\s*$")


def host_session(when, boots):
    """The boot that contains `when`, from `journalctl --list-boots --utc` lines."""
    for line in boots:
        m = BOOT.match(line)
        if not m:
            continue
        first, last = (datetime.datetime.strptime(m.group(i).strip(), "%a %Y-%m-%d %H:%M:%S")
                       for i in (1, 2))
        if first <= when <= last:
            return first, last
    return None, None


def launches_before(when, first, runs=RUNS):
    """The runs of the session that reached the card before `when`."""
    n = 0
    for run in sorted(runs.glob("linux-reference-*Z")):
        try:
            stamp = datetime.datetime.strptime(run.name[len("linux-reference-"):], STAMP)
        except ValueError:
            continue
        if not first <= stamp < when:
            continue
        def size(name):
            f = run / name
            return f.stat().st_size if f.is_file() else 0
        if not (size("qemu-stdout.log") and not size("serial.log")):
            n += 1
    return n


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("evidence")
    ap.add_argument("--launches-before", type=int, required=True)
    ap.add_argument("--runs", default=str(RUNS))
    args = ap.parse_args(argv[1:])
    lines = Path(args.evidence).read_text(errors="replace").splitlines()
    runs = [m.group(1) for l in lines if (m := RUN.match(l))]
    if not runs:
        print("FAIL the evidence names no run")
        return 1
    when = datetime.datetime.strptime(runs[-1][len("linux-reference-"):], STAMP)
    boots = subprocess.run(["journalctl", "--list-boots", "--utc", "--no-pager"],
                           capture_output=True, text=True).stdout.splitlines()
    first, _ = host_session(when, boots)
    if first is None:
        print("FAIL no boot of this host contains %s" % runs[-1])
        return 1
    n = launches_before(when, first, Path(args.runs))
    state = "power-cycled card" if n == 0 else "card carrying %d earlier launch(es)" % n
    print("host session began %sZ" % first.strftime("%Y-%m-%dT%H:%M:%S"))
    print("launches before %s in the session: %d (%s)" % (runs[-1], n, state))
    if n != args.launches_before:
        print("FAIL expected %d launches before" % args.launches_before)
        return 1
    print("ok: the boot's card state is named")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
