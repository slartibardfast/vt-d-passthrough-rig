#!/usr/bin/env python3
"""hang-crosstab.py - which boots hang? (plan/0012, call/0057's open question)

Crosses each recorded boot's outcome with three facts read from its own files:

  powerplay   `aborts` when the KD log carries cislands_hwmgr.c[6179], the memory-controller task's
              refusal, which stops PowerPlay's start; `continues` when it carries other cislands
              lines; `silent` when it carries none
  sram        whether the SMC SRAM read after the run holds Hawaii's firmware (smc_image_match.py)
  loads       whether the booted driver carries Hawaii's image and a guard that admits this card

A boot whose driver cannot be identified by digest is counted and not placed.

Usage: hang-crosstab.py [RUNS_DIR]
"""
import collections
import glob
import hashlib
import json
import os
import sys

import smc_image_match

RIG = os.path.dirname(os.path.abspath(__file__))
SMC_LOW, SMC_HIGH = 0xFA708, 0xFA70E     # the SMC upload guard's bounds, file offsets
SLOT = 0x319F20
REVISION = 0x28                          # this card's ASIC revision (call/0064)
OUTCOMES = {"measured-shutdown": "ended", "timeout-killed": "hung"}


def loads_hawaii(image, payload):
    return (image[SMC_LOW] <= REVISION < image[SMC_HIGH]
            and image[SLOT:SLOT + len(payload)] == payload)


def powerplay(log):
    if "cislands_hwmgr.c[6179]" in log:
        return "aborts"
    return "continues" if "cislands_" in log else "silent"


def drivers(payload):
    """digest -> does this driver load Hawaii's firmware; and channel digest -> driver digest."""
    known, channels = {}, {}
    for pattern in ("candidates/*.sys", "rea/*ati2mtag*.sys", "stageE/*.sys", "runs/channel-*/ati2mtag.sys"):
        for path in glob.glob(os.path.join(RIG, "work", pattern)):
            image = open(path, "rb").read()
            if len(image) > SLOT + len(payload):
                known[hashlib.sha256(image).hexdigest()] = loads_hawaii(image, payload)
    for path in glob.glob(os.path.join(RIG, "work", "channels", "*.json")):
        d = json.load(open(path))
        channels[d.get("image_sha256")] = d.get("candidate_sha256")
    for path in glob.glob(os.path.join(RIG, "work", "evidence", "*", "channels.tsv")):
        for line in open(path).read().splitlines()[1:]:
            f = line.split("\t")
            channels[f[3]] = f[1]
    return known, channels


def crosstab(runs, payload):
    known, channels = drivers(payload)
    table, unplaced = collections.defaultdict(collections.Counter), 0
    for path in sorted(glob.glob(os.path.join(runs, "*", "run.json"))
                       + glob.glob(os.path.join(runs, "invalid*", "*", "run.json"))):
        d, run = json.load(open(path)), os.path.dirname(path)
        outcome = OUTCOMES.get(d.get("outcome"))
        if outcome is None:
            continue
        driver = d.get("candidate_sha256") or channels.get(d.get("channel_sha256"))
        if driver not in known:
            unplaced += 1
            continue
        log = os.path.join(run, "kdc-live.log")
        pp = powerplay(open(log, errors="replace").read()) if os.path.exists(log) else "silent"
        sram, blob = "unread", os.path.join(run, "smc-after.bin")
        if os.path.exists(blob) and os.path.getsize(blob) >= len(payload):
            sram = "firmware" if smc_image_match.match(open(blob, "rb").read(), payload)["match"] else "none"
        display = "display DLL" if d.get("display_dll") else "-"
        table[(pp, "loads" if known[driver] else "does not", sram, display)][outcome] += 1
    return table, unplaced


def main(argv):
    runs = argv[1] if len(argv) > 1 else os.path.join(RIG, "work", "runs")
    try:
        payload = smc_image_match.payload_of(smc_image_match.DEFAULT_UCODE)
    except OSError as e:
        print("input error: %s" % e, file=sys.stderr)
        return 2
    table, unplaced = crosstab(runs, payload)
    print("powerplay\tdriver\tsram\tdisplay\thung\tboots")
    for key, c in sorted(table.items()):
        print("%s\t%d\t%d" % ("\t".join(key), c["hung"], c["hung"] + c["ended"]))
    print("%d boot(s) not placed: their driver is not identified by digest" % unplaced)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
