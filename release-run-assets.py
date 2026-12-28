#!/usr/bin/env python3
"""Release a gleaned run's heavy assets (call/0062).

A run is gleaned when its graded outcome is recorded outside the run dir — the plan rows,
receipts and MEMORY that judged it. The releaser checks that condition by name, records every
heavy artifact (32 MiB and more: the disks, the dumps, the channel images) into the run's
`released.tsv` — path, sha256, size, date — and deletes them. Files under the bound and the
manifests themselves stay; a run whose every file is heavy is refused, because a run with no
small record left is a run with no record at all.

The keep-list (`keep-runs.txt`, one run name per line, '#' comments) pins runs whose raw form
survives every release; it is dc's to edit, and the releaser never overrides it.

Usage: release-run-assets.py [--runs-root DIR] [--run NAME ... | --all]
                             [--plan-root DIR] [--keep-list FILE] [--bound BYTES] [--dry-run]
Exit:  0 released or skipped; 2 a run was refused (nothing released for it).
"""
import argparse
import datetime
import hashlib
import os
import sys
import time

RIG = os.path.dirname(os.path.abspath(__file__))
BOUND = 32 * 1024 * 1024
MANIFEST = "released.tsv"
KEEP_LIST = os.path.join(RIG, "keep-runs.txt")
PLAN_ROOT = os.path.pathsep.join([os.path.join(RIG, os.pardir, os.pardir)])


def load_keep_list(path):
    if not os.path.exists(path):
        return set()
    names = set()
    with open(path, errors="replace") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                names.add(os.path.basename(line.rstrip("/")))
    return names


def plan_text(plan_root):
    """The host's plan rows and MEMORY, concatenated once — the glean test reads this."""
    chunks = []
    for dirpath, _dirs, files in os.walk(plan_root):
        for fname in files:
            path = os.path.join(dirpath, fname)
            try:
                with open(path, errors="replace") as f:
                    chunks.append(f.read())
            except OSError:
                continue
    if os.path.exists(os.path.join(plan_root, "MEMORY.md")):
        pass  # MEMORY.md is walked above; kept for clarity
    return "\n".join(chunks)


def gleaned(name, plan_text):
    """The mechanical glean test: the run's name is recorded in the host's plan or MEMORY."""
    return name in plan_text


def existing_manifest(run_dir):
    entries = set()
    path = os.path.join(run_dir, MANIFEST)
    if os.path.exists(path):
        with open(path, errors="replace") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 2 and not parts[0].startswith("path"):
                    entries.add(parts[0])
    return entries


def release_run(run_dir, name, bound, keep, plan_text, assume_gleaned, dry):
    """Release one run dir. Returns (status, printed lines)."""
    lines = []
    if name in keep:
        lines.append("kept-run %s (keep-list)" % name)
        return "kept", lines
    if not assume_gleaned and not gleaned(name, plan_text):
        lines.append("skipped-run %s (not gleaned: the run's name is recorded in no plan row, "
                     "receipt or MEMORY entry)" % name)
        return "skipped", lines
    files = []
    for dirpath, _dirs, filenames in os.walk(run_dir):
        for fname in filenames:
            path = os.path.join(dirpath, fname)
            files.append((os.path.relpath(path, run_dir), path, os.path.getsize(path)))
    small = [rel for rel, _p, size in files if size < bound]
    if not small:
        lines.append("refused-run %s (every file is heavy; the run has no small record left)"
                     % name)
        return "refused", lines
    already = existing_manifest(run_dir)
    status = "ok"
    stamp = time.strftime("%Y-%m-%d")
    for rel, path, size in sorted(files):
        if size < bound or rel in already:
            continue
        if dry:
            lines.append("would-release %s (sha256 of %d bytes recorded, then deleted)" % (rel, size))
            continue
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
        with open(os.path.join(run_dir, MANIFEST), "a") as f:
            f.write("%s\t%s\t%d\t%s\t%s\n" % (rel, digest, size, stamp, "call/0062"))
        os.remove(path)
        lines.append("released %s sha256=%s size=%d" % (rel, digest, size))
        status = "ok"
    return status, lines


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs-root", default=os.path.join(RIG, "work", "runs"))
    ap.add_argument("--run", action="append", default=[],
                    help="a run directory name under --runs-root (repeatable)")
    ap.add_argument("--all", action="store_true", help="every run directory under --runs-root")
    ap.add_argument("--plan-root", default=os.path.abspath(os.path.join(RIG, os.pardir, os.pardir)),
                    help="the host root whose plan/ and MEMORY.md record the judgments")
    ap.add_argument("--keep-list", default=KEEP_LIST)
    ap.add_argument("--bound", type=int, default=BOUND,
                    help="heavy threshold in bytes (default 32 MiB)")
    ap.add_argument("--assume-gleaned", action="store_true",
                    help="release without the name check (first application of call/0062)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    if a.all:
        if not os.path.isdir(a.runs_root):
            sys.stderr.write("no runs root at %s\n" % a.runs_root)
            return 2
        names = sorted(os.listdir(a.runs_root))
    else:
        names = list(a.run)
        for name in names:
            if not os.path.isdir(os.path.join(a.runs_root, name)):
                sys.stderr.write("no such run directory: %s/%s\n" % (a.runs_root, name))
                return 2
    if not names:
        sys.stderr.write("name a --run or pass --all\n")
        return 2

    keep = load_keep_list(a.keep_list)
    text = plan_text(a.plan_root)
    status = 0
    for name in names:
        st, lines = release_run(os.path.join(a.runs_root, name), name, a.bound, keep,
                                text, a.assume_gleaned, a.dry_run)
        for line in lines:
            print(line)
        if st == "refused":
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main())
