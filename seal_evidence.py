#!/usr/bin/env python3
"""Seal a run's live-written files at guest end, so judges read frozen bytes.

A boot's processes keep writing into the run directory after the guest ends (kdc-live.log is
appended by the KD collector, run.json is amended, the monitor's dumps land late). A judge that
reads those live files grades bytes that can still change, which is how a guard line landed ~45 s
after row 15 and row 48 ended (call/0056). Sealing copies every live-written evidence file into
`<run>/sealed/` at guest end and writes `sealed/SHA256SUMS` with the guest-end UTC time; the
judges read only the sealed copy, and refuse a run that has none (an explicit `--legacy` reads the
recorded unsealed rows and the verdict names it).

THE CENSUS: every file a boot's processes write into a run directory, with its writer.

  inside the run directory
    run.json                run-experiment.sh (amended through the run)
    kdc-live.log            kdc.py, the KD collector
    kdc-detached.log        kdc.py when started detached (start-kd-host.sh)
    modules.txt             kdc.py
    seabios.log             QEMU (boot.py redirect)
    driver-stage.log        start-boot-detached.sh / run-driver.sh
    run-driver-detached.log start-boot-detached.sh
    captor-catches.log      the captor
    kd-out.log              the KD host relay (start-kd-host.sh)
    kd-hang.txt             the hung-KD command set (monq.py / the timeout path)
    feed-capture.log        feed-capture.py (redirect)
    feed-bind.log           feed-capture.py --bind-snapshot (redirect)
    feed/ready              feed-capture.py --ready-file
    feed/feed.jsonl         feed-capture.py, the frame ledger (append)
    feed/feed-*.png         feed-capture.py, every photographed frame carrying signal
    feed/frame-*.png        feed-capture.py, the same frame as the stream's own pixels
    snapshot-feed-*.png     feed-capture.py --snapshot / --bind-snapshot (place_snapshot) at the
                            run directory's top level
    hw-state/hold.txt       read-hw-state.py --out
    hw-state/hold.log       read-hw-state.py stdout/stderr redirect
    hw-state/close.txt      read-hw-state.py --out
    hw-state/close.log      read-hw-state.py stdout/stderr redirect
    dump.log                monq.py dump-guest-memory redirect
    pass-dump.elf           QEMU monitor dump-guest-memory
    pass-dump.sha256        its digest
    hang-dump.elf           QEMU monitor dump-guest-memory (timeout path)
    hang-dump.sha256        its digest
    pass-registers-paused.txt, pass-pic.txt, pass-irq.txt      monq.py info redirects
    timeout-registers-1.txt, timeout-registers-2.txt, timeout-registers-paused.txt,
    timeout-pic.txt, timeout-irq.txt                           monq.py info redirects
    intx-before.json, intx-10s.json, intx-60s.json, intx-end.json, intx-timeout.json
                            the interrupt counters
    vfio-trace.log          QEMU trace when SMC_TRACE is set
    powerdown.out, quit.out the guest-end marker file
    bar-check-after-exit.json, bar-check-after-exit.err        bar-check.py after exit
    smc-after.bin, smc-after.json, smc-after.stdout.json, smc-after.err
                            hawaii_cfg_reset.py smc-sram read
    evidence-list.txt       the overlay read-off listing (tee)
    evidence/MANIFEST.tsv   the overlay read-off loop (path, sha256, mtime)
    evidence/WINDOWS/*      the overlay read-off loop (sudo cp -p from the overlay mount)
    channel-manifest.json   cp of <channel>.json
    overlay.qcow2, gpudrv.img  the disks - live-written, NOT sealed: large artifacts, never
                               judged; named here so the omission is stated, not silent
  beside the run (the evidence directory)
    row-N.guard.log         attribution-ladder.sh redirect of sensor-guard.py (sealed first, as
                            sealed/guard.log)
    row-N.log               attribution-ladder.sh redirect of run-experiment.sh
    ce-run.sh's $S/progress.log: the shared, row-spanning progress log
    ce-run.sh's $S/<row>/:  state.txt, state-evidence.txt, verdict.txt, judged.txt,
                            smc-sram-before.json, smc-after.txt, replaced.log, intx-*.json
                            - ce-run.sh's own row trail; the judged run it seals is work/runs/<row>

The sealed manifest, `sealed/SHA256SUMS`, is a comment line `# sealed <UTC>` followed by
`<sha256>  <relpath>` lines, so `sha256sum -c sealed/SHA256SUMS` verifies it. A seal is written
once; an existing `sealed/` is refused, never overwritten.

Usage: seal_evidence.py <run-dir> [--guard-log PATH] [--extra PATH]...
       seal_evidence.py --verify <run-dir>
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone

SEALED = "sealed"
MANIFEST = "SHA256SUMS"

# The census above, as relative paths inside a run directory.
CENSUS = [
    "run.json", "kdc-live.log", "kdc-detached.log", "modules.txt", "seabios.log",
    "driver-stage.log", "run-driver-detached.log", "captor-catches.log", "kd-out.log",
    "kd-hang.txt",
    "feed-capture.log", "feed-bind.log", "feed/ready",
    "hw-state/hold.txt", "hw-state/hold.log", "hw-state/close.txt", "hw-state/close.log",
    "dump.log", "pass-dump.elf", "pass-dump.sha256", "hang-dump.elf", "hang-dump.sha256",
    "pass-registers-paused.txt", "pass-pic.txt", "pass-irq.txt",
    "timeout-registers-1.txt", "timeout-registers-2.txt", "timeout-registers-paused.txt",
    "timeout-pic.txt", "timeout-irq.txt",
    "intx-before.json", "intx-10s.json", "intx-60s.json", "intx-end.json", "intx-timeout.json",
    "vfio-trace.log", "powerdown.out", "quit.out",
    "bar-check-after-exit.json", "bar-check-after-exit.err",
    "smc-after.bin", "smc-after.json", "smc-after.stdout.json", "smc-after.err",
    "evidence-list.txt", "channel-manifest.json",
]
GLOBS = ["intx-*.json", "snapshot-feed-*.png"]
TREES = ["evidence", "feed"]


class SealError(Exception):
    pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _copy(src, sealed_dir, rel):
    dst = os.path.join(sealed_dir, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    return (rel, sha256_file(dst))


def seal(run_dir, guard_log=None, extras=(), when=None):
    """Seal run_dir into run_dir/sealed/; returns the manifest path. Refuses an existing seal.

    The copy plan is built and validated before anything is written, and a failed copy removes
    the sealed directory, so no partial seal is left behind to block a retry.
    """
    run_dir = os.path.normpath(run_dir)
    if not os.path.isdir(run_dir):
        raise SealError("%s is not a run directory" % run_dir)
    sealed_dir = os.path.join(run_dir, SEALED)
    if os.path.exists(sealed_dir):
        raise SealError("refusing to re-seal: %s already exists" % sealed_dir)
    plan = []
    seen = set()
    extra_names = set()

    def propose(src, rel, name_clash=False):
        if rel in seen:
            if name_clash or rel in extra_names:
                raise SealError("extra named %s collides with a sealed path" % rel)
            return
        seen.add(rel)
        plan.append((src, rel))

    if guard_log and os.path.exists(guard_log):
        propose(guard_log, "guard.log")
    for extra in extras:
        if not os.path.exists(extra):
            raise SealError("extra file does not exist: %s" % extra)
        rel = os.path.basename(extra)
        if rel == "guard.log":
            raise SealError("extra named %s collides with the sealed guard log" % rel)
        extra_names.add(rel)
        propose(extra, rel, name_clash=True)
    for rel in CENSUS:
        src = os.path.join(run_dir, rel)
        if os.path.isfile(src):
            propose(src, rel)
    for pat in GLOBS:
        for src in sorted(__import__("glob").glob(os.path.join(run_dir, pat))):
            if os.path.isfile(src):
                propose(src, os.path.relpath(src, run_dir))
    for tree in TREES:
        src_tree = os.path.join(run_dir, tree)
        if os.path.isdir(src_tree):
            for dirpath, _, names in os.walk(src_tree):
                for name in sorted(names):
                    src = os.path.join(dirpath, name)
                    propose(src, os.path.relpath(src, run_dir))
    when = when or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    os.makedirs(sealed_dir)
    try:
        entries = [_copy(src, sealed_dir, rel) for src, rel in plan]
        manifest = os.path.join(sealed_dir, MANIFEST)
        with open(manifest, "w") as f:
            f.write("# sealed %s\n" % when)
            for rel, digest in entries:
                f.write("%s  %s\n" % (digest, rel))
    except BaseException:
        shutil.rmtree(sealed_dir, ignore_errors=True)
        raise
    return manifest


def sealed_time(run_dir):
    """The UTC time written into sealed/SHA256SUMS, or None."""
    manifest = os.path.join(run_dir, SEALED, MANIFEST)
    if not os.path.exists(manifest):
        return None
    with open(manifest) as f:
        first = f.readline().strip()
    if first.startswith("# sealed "):
        return first[len("# sealed "):]
    return None


def verify(run_dir):
    """Check every sealed file against sealed/SHA256SUMS; returns a list of problems."""
    sealed_dir = os.path.join(run_dir, SEALED)
    manifest = os.path.join(sealed_dir, MANIFEST)
    if not os.path.exists(manifest):
        return ["no sealed manifest at %s" % manifest]
    problems = []
    listed = set()
    with open(manifest) as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            digest, rel = line.split("  ", 1)
            listed.add(rel)
            path = os.path.join(sealed_dir, rel)
            if not os.path.isfile(path):
                problems.append("missing: %s" % rel)
            elif sha256_file(path) != digest:
                problems.append("drift: %s" % rel)
    for dirpath, _, names in os.walk(sealed_dir):
        for name in names:
            rel = os.path.relpath(os.path.join(dirpath, name), sealed_dir)
            if rel != MANIFEST and rel not in listed:
                problems.append("unlisted: %s" % rel)
    return problems


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("run_dir")
    ap.add_argument("--guard-log", default=None)
    ap.add_argument("--extra", action="append", default=[])
    ap.add_argument("--verify", action="store_true")
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    if a.verify:
        problems = verify(a.run_dir)
        for p in problems:
            print(p)
        return 1 if problems else 0
    try:
        manifest = seal(a.run_dir, guard_log=a.guard_log, extras=a.extra)
    except SealError as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps({"sealed": manifest, "time": sealed_time(a.run_dir)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
