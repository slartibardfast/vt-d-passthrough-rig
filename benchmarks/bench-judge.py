#!/usr/bin/env python3
"""Judge the benchmark result series the in-guest runner wrote to the channel (plan/0013#the-benchmark-harness).

The runner writes one fixed-format series:

  bench-format=1
  bench-run-id=<the run's nonce>
  benchmark=<id> status=missing
  benchmark=<id> status=ran rc=<exit code> log=<raw log in bench-logs>
  bench-done

with one line per benchmark the manifest lists (3dmark06, fear, gdi2d). A `ran` line's raw log
is parsed for the benchmark's own figures:

  3dmark06  a line `3DMark Score: <integer>` (drive-3dmark06.exe copies it from the program's window)
  fear      Min/Avg/Max integers             (the built-in test's summary)
  gdi2d     `gdi2d score=<int> ops=<int> ms=<int>` (this rig's tool)

The judge never writes an image and never opens the card: it reads the series, reads the logs
beside it, and exits 0 only when every expected benchmark parsed. Statuses:
  ok        ran and parsed
  failed    ran but exited non-zero, or its log carried no parsable figure
  missing   the runner found no binary for it
Usage: bench-judge.py --results FILE [--logs DIR]
Exit:  0 every expected benchmark parsed; 1 any missing/failed; 2 malformed series.
"""
import argparse
import re
import sys

FORMAT_LINE = "bench-format=1"
DONE_LINE = "bench-done"

PARSERS = {
    "3dmark06": lambda text: _first_int(re.search(r"^3DMark(?:06)? Score:? (\d+)", text, re.I | re.M)),
    "fear": lambda text: _mins_avgs_maxes(text),
    "gdi2d": lambda text: _gdi2d(text),
}


def _first_int(match):
    if not match:
        return None
    return {"score": int(match.group(1))}


def _mins_avgs_maxes(text):
    low = text.lower()
    mins = re.search(r"\bmin(?:imum)?\D{0,12}(\d+)", low)
    avg = re.search(r"\bavg(?:erage)?\D{0,12}(\d+)", low)
    mx = re.search(r"\bmax(?:imum)?\D{0,12}(\d+)", low)
    if not (mins and avg and mx):
        return None
    return {"min_fps": int(mins.group(1)), "avg_fps": int(avg.group(1)),
            "max_fps": int(mx.group(1))}


def _gdi2d(text):
    m = re.search(r"\bscore=(\d+)\s+ops=(\d+)\s+ms=(\d+)", text)
    if not m:
        return None
    return {"score": int(m.group(1)), "ops": int(m.group(2)), "ms": int(m.group(3))}


def manifest_ids():
    ids = []
    path = __import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "binaries.tsv")
    with open(path) as f:
        lines = [l.rstrip("\n") for l in f if l.strip() and not l.startswith("id\t")]
    for line in lines:
        ids.append(line.split("\t")[0])
    return ids


def parse_series(path, expected):
    """Parse the fixed-format series into (runid, rows) or raise ValueError."""
    with open(path, errors="replace") as f:
        raw = f.read()
    lines = [l.strip() for l in raw.replace("\r\n", "\n").split("\n") if l.strip()]
    if not lines or lines[0] != FORMAT_LINE:
        raise ValueError("first line must be %s" % FORMAT_LINE)
    if not lines[-1] == DONE_LINE:
        raise ValueError("last line must be %s" % DONE_LINE)
    rows = []
    runid = None
    for line in lines[1:-1]:
        if line.startswith("bench-run-id="):
            if runid is not None:
                raise ValueError("bench-run-id appears twice")
            runid = line.split("=", 1)[1]
            if not runid or runid == "no-runid-file":
                raise ValueError("the series carries no run nonce")
            continue
        m = re.fullmatch(r"benchmark=([A-Za-z0-9_.-]+) status=(missing|ran)(?: rc=(\d+) log=(\S+))?",
                         line)
        if not m:
            raise ValueError("not a benchmark result line: %r" % line)
        bid, status, rc, log = m.group(1), m.group(2), m.group(3), m.group(4)
        if status == "ran" and (rc is None or log is None):
            raise ValueError("a ran line needs rc= and log=: %r" % line)
        rows.append({"id": bid, "status": status, "rc": rc, "log": log})
    seen = [r["id"] for r in rows]
    if seen != list(expected):
        raise ValueError("expected one line per %s, got %s" % (list(expected), seen))
    if runid is None:
        raise ValueError("no bench-run-id line")
    return runid, rows


def judge(results_path, logs_dir):
    expected = manifest_ids()
    runid, rows = parse_series(results_path, expected)
    print("bench-run-id %s" % runid)
    ok = True
    for row in rows:
        bid, status = row["id"], row["status"]
        if status == "missing":
            print("%-9s missing (the runner found no binary; the image step stops for dc)" % bid)
            ok = False
            continue
        rc = int(row["rc"])
        try:
            with open("%s/%s" % (logs_dir.rstrip("/"), row["log"]), errors="replace") as f:
                text = f.read()
        except OSError as e:
            print("%-9s failed (rc=%s, log unreadable: %s)" % (bid, rc, e))
            ok = False
            continue
        if rc != 0:
            print("%-9s failed (rc=%s)" % (bid, rc))
            ok = False
            continue
        figures = PARSERS[bid](text)
        if figures is None:
            print("%-9s failed (its log carried no parsable figure)" % bid)
            ok = False
            continue
        print("%-9s ok %s" % (bid, " ".join("%s=%s" % kv for kv in sorted(figures.items()))))
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True, help="the bench-results.txt the runner wrote")
    ap.add_argument("--logs", required=True, help="the bench-logs directory beside it")
    a = ap.parse_args(argv)
    try:
        return judge(a.results, a.logs)
    except (ValueError, OSError) as e:
        sys.stderr.write("malformed series: %s\n" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
