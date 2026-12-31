#!/usr/bin/python3
"""Watch a running guest: how busy the card is and what the guest says, and end a hold that does nothing.

Boot 120 (2026-12-30) held the card idle for 25 minutes behind a dialog box. This prints a line every ten
seconds, and touches `end-hold` in the run directory, which run-experiment.sh looks for, as soon as the
workload is finished or stuck. The guest still shuts down through the run's own ending.

  busy   share of samples with GRBM_STATUS (0x8010) bit 31, GUI_ACTIVE, set; about 400 samples a second
  se     the same share for each of the four shader engines, any busy bit of GRBM_STATUS_SEn set
  guest  the last new line of the guest's bench-logs, read from the run's copy of the driver volume

It reads the SMC through index pair 1; pair 2 is the sensor guard's and pair 0 the driver's.
With --hands-off N it does not open the card for the first N seconds. Boot 129 hung a second after the driver
loaded, while this was reading the card, so the two have to be told apart.
Usage: sudo live-watch.py --run DIR --out FILE.jsonl [--idle 90] [--start 150] [--hands-off 0]
"""
import argparse
import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

RIG = os.path.dirname(os.path.abspath(__file__))
GRBM_STATUS = 0x8010
GUI_ACTIVE = 1 << 31
GRBM_STATUS_SE = (0x8014, 0x8018, 0x8038, 0x803C)
SE_BUSY = 0xFFC00000   # every busy bit of GRBM_STATUS_SEn, BCI (22) to CB (31)
BUSY = 0.02         # a second counts as work above this share; a desktop repaint stays below it


def decide(now, began, started_at, last_work, done, idle, start):
    """Why the hold should end now, or None. Work is a busy card or a new line from the guest."""
    if done:
        return "the workload is finished"
    if started_at is None:
        return "no workload after %ds" % start if now - began >= start else None
    if now - max(last_work, started_at) >= idle:
        return "the card idle and the guest silent for %ds" % idle
    return None


def guest_text(run):
    """(lines of every bench log, finished) from the driver volume, read through a fresh read-only mount."""
    image = os.path.join(run, "gpudrv.img")
    where = tempfile.mkdtemp(prefix="live-watch-")
    lines, done = [], False
    try:
        if subprocess.run(["mount", "-o", "ro,loop,offset=%d" % (2048 * 512), image, where],
                          capture_output=True).returncode == 0:
            try:
                for path in sorted(glob.glob(where + "/bench-logs/*")) + [where + "/bench-results.txt"]:
                    try:
                        with open(path, encoding="latin1") as f:
                            text = f.read()
                    except OSError:
                        continue
                    lines += [x.strip() for x in text.splitlines() if x.strip()]
                    done = done or (path.endswith("bench-results.txt") and "bench-done" in text)
            finally:
                subprocess.run(["umount", where], capture_output=True)
    finally:
        os.rmdir(where)
    return lines, done


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--idle", type=int, default=90)
    ap.add_argument("--start", type=int, default=150)
    ap.add_argument("--hands-off", type=int, default=0)
    a = ap.parse_args(argv)
    spec = importlib.util.spec_from_file_location("sensor_guard", os.path.join(RIG, "sensor-guard.py"))
    guard = importlib.util.module_from_spec(spec)
    sys.path.insert(0, RIG)
    spec.loader.exec_module(guard)
    time.sleep(a.hands_off)
    bar = guard.open_bar()
    out = open(a.out, "x", buffering=1)
    began = last_work = time.time()
    started_at = None
    seen, tick, ended = set(), 0, False
    while subprocess.run([RIG + "/guest-running.sh", "check"], capture_output=True).returncode == 0:
        second, n, hits, engines = time.time() + 1, 0, 0, [0, 0, 0, 0]
        while time.time() < second:
            hits += bool(bar.rd(GRBM_STATUS) & GUI_ACTIVE)
            for i, reg in enumerate(GRBM_STATUS_SE):
                engines[i] += bool(bar.rd(reg) & SE_BUSY)
            n += 1
            time.sleep(0.002)
        now, busy, tick = time.time(), hits / n, tick + 1
        row = {"t": now, "busy": round(busy, 3), "se": [round(x / n, 3) for x in engines]}
        bar.wr(0x208, 0x80000004)
        if not bar.rd(0x20C) & 1:                       # the SMC clock is on
            def smc(index):
                bar.wr(0x208, index)
                return bar.rd(0x20C)
            row["profile"] = hex(smc(0xC0200014))
            row["temp_c"] = guard.decode_temperature(smc(0xC0300014)) / 1000
            duty, full = (smc(0xC0300008) >> 9) & 255, smc(0xC0300068) & 255
            row["fan_pct"] = guard.decode_fan_percent(duty=duty, duty100=full) if full else None
        row["link"] = [open("/sys/bus/pci/devices/0000:02:00.0/current_link_" + k).read().strip()
                       for k in ("speed", "width")]
        if busy > BUSY:
            last_work = now
        out.write(json.dumps(row) + "\n")
        if tick % 10:
            continue
        lines, done = guest_text(a.run)
        new = [x for x in lines if x not in seen]
        seen.update(new)
        for x in new:
            out.write(json.dumps({"t": now, "guest": x}) + "\n")
        if new:
            last_work = now
            if started_at is None and any("status=started" in x for x in lines):
                started_at = now
        print("%s busy=%3.0f%% profile=%s %sC fan=%s%% link=%s | %s" % (
            time.strftime("%H:%M:%S"), busy * 100, row.get("profile"), row.get("temp_c"), row.get("fan_pct"),
            " x".join(row["link"]), (new or ["-"])[-1][:120]), flush=True)
        why = None if ended else decide(now, began, started_at, last_work, done, a.idle, a.start)
        if why:
            ended = True
            open(os.path.join(a.run, "end-hold"), "w").write(why + "\n")
            print("ending the hold: " + why, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
