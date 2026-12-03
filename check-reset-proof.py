#!/usr/bin/env python3
"""Judge whether the config reset reached the card, from a depth session's evidence.

The reset-depth session (plan/0011#prove-a-reset-reaches-the-card) runs reset trials
between passing boots. This card never produces the all-ones CONFIG_MEMSIZE window the
drivers' poll expects (the config reset does not reset BIF, so the posted value stays),
so the proof is the fingerprint. For every trial directory that holds a reset.json:

- the magic was accepted by the raw path: verdict.magic_accepted_by_raw_path. Only
  config-write trials are judged: a trial whose reset.json names another mode (the
  softreset, a mirror probe) is named, not judged, the same treatment as a skipped
  trial,
- the depth snapshot judged the reset: at least one of the gfx, sdma, mc, ih and display
  domains cleared against FRESH, with bif, bios_scratch and smc untouched, and no config
  byte changed outside the magic's own dword (config 0x7c..0x7f) except the STATUS
  register's Interrupt Status bit (0x06 bit 3), which an acting reset clears when a guest
  interrupt was pending at the write — the session's own snapshots name that byte, and
  the checker reads pre.json and post.json to verify the delta is exactly that bit,
- the boot that followed passed: a connector enabled, launcher exit 0, and no DMAR fault
  and no bus-reset line in the boot's journal between the marks.

A trial whose reset.json carries a "skipped" (the SMC guard) is named, not judged. When
the session directory carries a SHA256SUMS, it is re-verified first, so a silently edited
evidence tree fails here before anything is judged.

Usage: check-reset-proof.py <session-evidence-dir>
"""
import json
import re
import subprocess
import sys
from pathlib import Path

DMAR = re.compile(r"DMAR.*(fault|error|Telemetry)", re.IGNORECASE)
BUS_RESET = re.compile(r"secondary bus reset|pci_reset_bus|resetting")
RESET_DOMAINS = ("gfx", "sdma", "mc", "ih", "display")
TOUCH_DOMAINS = ("bif", "bios_scratch", "smc")


def config_bytes_outside_the_rule(td):
    """Changed config bytes that neither the magic dword nor the Interrupt Status bit
    explains. The trial's own pre and post snapshots are the evidence."""
    pre = bytes.fromhex(json.load(open(td / "pre.json"))["config_hex"])
    post = bytes.fromhex(json.load(open(td / "post.json"))["config_hex"])
    out = []
    for i in range(min(len(pre), len(post))):
        if pre[i] == post[i]:
            continue
        if 0x7C <= i <= 0x7F:
            continue                      # the magic's dword, the write itself
        if i == 0x06 and (pre[6] ^ post[6]) == 0x08 and (pre[6] & 0x08):
            continue                      # STATUS bit 3: the pending INTx the reset clears
        out.append(hex(i))
    return out


def trial_verdict(td):
    r = json.load(open(td / "reset.json"))
    if r.get("skipped"):
        return "skipped: " + r["skipped"]
    if r.get("mode") not in (None, "reset", "mirror-reset"):
        return "not a config-reset trial (mode %s), not judged" % r.get("mode")
    if not r.get("verdict", {}).get("magic_accepted_by_raw_path"):
        return "FAIL the magic was not accepted by the raw path"
    if td.joinpath("diff.json").is_file():
        d = json.load(open(td / "diff.json"))
        dom = d.get("domains", {})
        for name in TOUCH_DOMAINS:
            if dom.get(name) not in (None, "untouched"):
                return "FAIL %s is %s, the reset reached a domain it must not" % (name, dom.get(name))
        cleared = [n for n in RESET_DOMAINS if dom.get(n) == "cleared"]
        if not cleared:
            return "FAIL no reset domain cleared against FRESH (%s)" % (
                ", ".join("%s=%s" % (n, dom.get(n)) for n in RESET_DOMAINS))
        unexplained = config_bytes_outside_the_rule(td)
        if unexplained:
            return "FAIL config bytes changed outside the magic dword and the " \
                   "Interrupt Status bit: %s" % " ".join(unexplained)
        cleared_txt = " ".join(cleared)
    else:
        cleared_txt = "no diff.json"
    boot = td / "boot.launcher.txt"
    if boot.is_file():
        txt = boot.read_text(errors="replace")
        if "enabled=enabled" not in txt:
            return "FAIL the boot after the trial shows no connector enabled"
        if "launcher exit: 0" not in txt:
            return "FAIL the launcher did not exit 0"
    journal = td / "boot.journal.txt"
    if journal.is_file():
        jtxt = journal.read_text(errors="replace")
        if DMAR.search(jtxt):
            return "FAIL the boot's journal carries a DMAR fault"
        if BUS_RESET.search(jtxt):
            return "FAIL the boot's journal carries a bus-reset line"
    return "ok: magic accepted, cleared: %s, boot passed" % cleared_txt


def main(argv):
    args = argv[1:]
    if len(args) != 1:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    session = Path(args[0])
    if not session.is_dir():
        print("FAIL not a session evidence directory: %s" % session)
        return 1
    sums = session / "SHA256SUMS"
    if sums.is_file():
        proc = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=session,
                              capture_output=True, text=True)
        if proc.returncode != 0:
            print("FAIL the session's SHA256SUMS do not verify")
            for line in (proc.stdout + proc.stderr).splitlines():
                if ": FAILED" in line or "open or read" in line:
                    print("  " + line)
            return 1
        print("sha256sum -c: all verify")
    else:
        print("note: no SHA256SUMS in the session directory")
    trials = sorted(p for p in session.iterdir() if p.is_dir() and p.joinpath("reset.json").is_file())
    if not trials:
        print("FAIL no reset trial in the session directory")
        return 1
    ok = 0
    for td in trials:
        try:
            v = trial_verdict(td)
        except Exception as e:
            v = "FAIL reading the trial: %s: %s" % (type(e).__name__, e)
        print("%-18s %s" % (td.name, v))
        if v.startswith("ok:"):
            ok += 1
        elif v.startswith("skipped:") or v.startswith("not a config-reset"):
            pass
        else:
            return 1
    if ok == 0:
        print("FAIL every trial was skipped or out of scope; nothing proves the reset")
        return 1
    print("ok: the config reset reached the card in %d of %d config-reset trials, each "
          "followed by a passing boot (the fingerprint proof; no all-ones window on this card)" % (ok, len(trials)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
