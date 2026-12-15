#!/usr/bin/env python3
"""Judge the Linux reference evidence: a working CP, a failed init, or the wedge by a second driver.

The evidence file is read-hw-state.py's transcript with appended `guest` and `glkvm` lines.
The check recomputes everything from the register words, and passes only when the evidence is
self-consistent and names one of four outcomes:

- working: the ring is armed, `GUI_ACTIVE` (bit 31 of `GRBM_STATUS`) is clear in every sample,
  no fault is latched, and the driver's log carries no failure line. A working reference
  must also report a DRM connector connected and enabled, and the GLKVM observation with a
  live signal;
- wedge: the ring is armed, `GUI_ACTIVE` is set in every sample, `CP_STAT` reads `0x84008000`,
  the read and write pointers are equal, and the driver's log carries a ring-test failure. That
  is the Catalyst hang's signature under another driver;
- stalled: the ring is armed and busy, no fault is latched, and the driver's log carries a
  ring-test failure;
- init failed: the driver's log carries `hw_init of IP block <name> failed <code>` beside
  `Fatal error during GPU init`, and the samples name none of the three outcomes above. The
  class is the block's (`cik_sdma` is sdma, `gfx_v7_0` is compute, any other block is named
  as it reads) and the stage is that line's kernel timestamp. The ring-test line is optional:
  it names the exact ring when the capture carries it.

The GLKVM observation is required for a pass only. A named failure is accepted without it,
because a driver that died at its init brings up no display. Every accepted run prints its
outcome class, `pass` or `failure`, so no named failure reads as a pass.

Usage: check-linux-reference.py <evidence.txt> [--expect any|working|wedge|stalled|not-working]

`--expect` turns the judge into a gate for one named outcome: the run fails when the evidence names
another (plan/0010). Without it any self-consistent outcome passes. `not-working` covers the
three failure outcomes.
"""
import os
import re
import sys

REQUIRED = ("GRBM_STATUS", "CP_STAT", "CP_STALLED_STAT1", "CP_STALLED_STAT2", "CP_STALLED_STAT3",
            "CP_ME_CNTL", "CP_MEC_CNTL", "RLC_CNTL", "CP_RB0_BASE", "CP_RB0_CNTL", "CP_RB0_WPTR",
            "CP_RB0_RPTR", "CP_PFP_UCODE_ADDR", "CP_ME_RAM_WADDR", "VM_CONTEXT0_CNTL",
            "VM_CONTEXT0_PAGE_TABLE_BASE_ADDR", "VM_CONTEXT0_PAGE_TABLE_START_ADDR",
            "VM_CONTEXT0_PAGE_TABLE_END_ADDR", "VM_CONTEXT1_PROTECTION_FAULT_STATUS", "VM_0x14D8",
            "MC_VM_FB_LOCATION")
WEDGE_CP_STAT = 0x84008000
FAULT_STATUS = ("VM_0x14D8", "VM_CONTEXT1_PROTECTION_FAULT_STATUS")
FAILURE = re.compile(r"(ring \S+ test failed|ring \d+ test failed|ib ring test failed|ring test failed"
                     r"|gfx ring test failed|ring gfx test failed|ring gfx timeout|GPU reset"
                     r"|Fatal error during GPU init|hw_init of IP block <\S+> failed)", re.I)
HW_INIT = re.compile(r"hw_init of IP block <(\S+)> failed (-?\d+)")
FATAL = re.compile(r"Fatal error during GPU init", re.I)
KMSG_TIME = re.compile(r"\[\s*(\d+\.\d+)\]")
GFX_BLOCK = "gfx_v7_0"
INIT_CLASS = {"cik_sdma": "sdma", GFX_BLOCK: "compute"}


def parse(path):
    samples, current = [], None
    guest, glkvm, journal, digests, traces = [], [], [], [], []
    if not os.path.exists(path):
        return samples, guest, glkvm
    with open(path, "rb") as handle:
        for raw in handle:
            line = raw.decode("utf-8", "replace").strip()
            if line == "sample":
                current = {}
                samples.append(current)
            m = re.match(r"^reg (\S+) (0x[0-9A-Fa-f]{4}) (0x[0-9A-Fa-f]{8})$", line)
            if m and current is not None:
                current[m.group(1)] = (int(m.group(2), 16), int(m.group(3), 16))
            if line.startswith("guest "):
                guest.append(line[6:])
            if line.startswith("glkvm "):
                glkvm.append(line[6:])
            if line.startswith("journal "):
                journal.append(line[8:])
            if line.startswith("qemu-sha256 "):
                digests.append(line[12:].strip())
            if line.startswith("trace "):
                traces.append(line[6:])
    return samples, guest, glkvm, journal, digests, traces


def step_witness(path, n):
    """The launcher's own record of this launch, read as the reset-path witness (call/0037).

    The line is chosen by position because the step appends exactly one line per launch, so a capture that
    counted the log before starting can name the line its own boot wrote. The branch has to agree with the
    actions the line carries, and the `boot` branch, which writes nothing, is a witness only when the card
    read unposted, the state call/0038 says needs no write.
    """
    import hashlib
    import json
    try:
        lines = open(path, errors="replace").read().splitlines()
    except OSError:
        return None, "no step log at %s" % path
    if n < 1 or n > len(lines):
        return None, "the step log %s holds %d line(s); line %d would be this launch's" % (path, len(lines), n)
    try:
        d = json.loads(lines[n - 1])
    except ValueError:
        return None, "step line %d of %s is not JSON" % (n, path)
    branch = d.get("branch")
    cmds = [a.get("cmd", "") for a in d.get("actions", [])]
    wrote = [c for c in cmds if c.startswith("reset ")]
    released = any(c.startswith("smc-start") for c in cmds)
    suspended = any("rtcwake" in c for c in cmds)
    digest = hashlib.sha256(lines[n - 1].encode("utf-8", "replace")).hexdigest()[:16]
    cite = "step line %d of %s (%s), branch %s" % (n, path, digest, branch)
    if branch in ("reset", "release-reset"):
        if not wrote:
            return None, "%s names no config write among its actions" % cite
        if branch == "release-reset" and not released:
            return None, "%s claims a release it did not run" % cite
        if d.get("scope_at_write") != "gfx":
            return None, "%s wrote at scope %s, which the campaign does not call acting" % (
                cite, d.get("scope_at_write"))
        return True, cite
    if branch == "s3":
        return (True, cite) if suspended else (None, "%s names no suspend" % cite)
    if branch == "boot":
        if wrote or suspended:
            return None, "%s says the card booted directly yet records an action" % cite
        before = d.get("before") or {}
        # The gate's posted test was re-keyed to amdgpu's CIK scratch predicate on
        # 2026-12-10 (baco-superset-20261210.md): a direct boot is a witness when the
        # step's asic_init_complete reads false, even though the old memsize `posted`
        # can read true on the post-BACO bytes. Lines written before the re-key carry
        # no asic_init_complete, so they fall back to the memsize reading they were
        # written under.
        if "asic_init_complete" in before:
            posted, name = before.get("asic_init_complete"), "asic_init_complete"
        else:
            posted, name = before.get("posted"), "posted"
        if posted is not False:
            return None, "%s is the direct-boot branch, but the card read %s=%s" % (
                cite, name, posted)
        return True, cite
    if branch == "baco":
        # The universal reset (baco-universal-20261210.md): the step's cycle is the reset, and
        # the line is a witness only when its own verify passed. A baco-fallback line is not
        # accepted, because the cell it belongs to is the fallback's, not the cycle's.
        verify = (d.get("baco") or {}).get("verify") or {}
        if verify.get("ok") is True:
            return True, cite
        return None, "%s names the baco branch but its verify did not pass" % cite
    if branch == "dead-card":
        return None, "%s refused the boot, so nothing was reset" % cite
    return None, "%s names a branch the judge does not know" % cite


def fields_report(path):
    """Report the task's SMC/DPM fields from recorded files, naming what no file carries."""
    import hashlib
    import os
    import struct
    here = os.path.dirname(os.path.abspath(__file__))
    uc = os.path.join(here, "work", "linux-reference", "hawaii_smc.bin")
    if not os.path.exists(uc):
        print("smc-image: MISSING (%s)" % uc)
        return 0
    blob = open(uc, "rb").read()
    size, offset = struct.unpack_from("<II", blob, 20)
    payload = blob[offset:offset + size]
    hdr = offset
    entry = int.from_bytes(blob[hdr + 0x20:hdr + 0x24], "big")
    dpm = int.from_bytes(blob[hdr + 0x34:hdr + 0x38], "big")
    print("smc-image: %s load=0x20000 size=0x%x sha256=%s entry=%#x dpm-table=%#x"
          % (uc, size, hashlib.sha256(payload).hexdigest(), entry, dpm))
    lines = []
    if os.path.exists(path):
        for line in open(path, errors="replace"):
            if re.search(r"\bsmc\b", line, re.I):
                lines.append(line.strip())
    print("smc-state: %s" % (" | ".join(lines[:4]) if lines else "MISSING (no smc line in the evidence)"))
    print("dpm-tables: MISSING (no recorded file carries the runtime DPM table; "
          "the SMC names it at 0x%x and the VBIOS arrays give the levels)" % dpm)
    print("boost-sclk: MISSING (no recorded sclk sample; the VBIOS clock array caps at 1040/1300 MHz, "
          "which a reference boot would have to confirm at runtime)")
    return 0


def main(argv):
    args, expect = [], "any"
    step_log, step_line = "", 0
    skip = ""
    if "--fields" in argv[1:]:
        rest = [a for a in argv[1:] if a != "--fields"]
        if not rest:
            print("usage: check-linux-reference.py <evidence.txt> --fields", file=sys.stderr)
            return 2
        return fields_report(rest[0])
    for a in argv[1:]:
        if skip:
            if skip == "--expect":
                expect, skip = a, ""
            elif skip == "--step-log":
                step_log, skip = a, ""
            else:
                step_line, skip = int(a), ""
        elif a in ("--expect", "--step-log", "--step-line"):
            skip = a
        else:
            args.append(a)
    if len(args) != 1 or expect not in ("any", "working", "wedge", "stalled", "not-working"):
        print("usage: check-linux-reference.py <evidence.txt> [--expect any|working|wedge] "
              "[--step-log FILE --step-line N]", file=sys.stderr)
        return 2
    path = args[0]
    samples, guest, glkvm, journal, digests, traces = parse(path)
    if len(samples) < 2:
        print("FAIL %d sample(s), need two or more" % len(samples))
        return 1
    busy, armed, equal, stat, faults = [], True, True, [], []
    for n, s in enumerate(samples, 1):
        missing = [r for r in REQUIRED if r not in s]
        if missing:
            print("FAIL sample %d missing %s" % (n, " ".join(missing)))
            return 1
        armed &= s["CP_RB0_BASE"][1] != 0
        equal &= s["CP_RB0_WPTR"][1] == s["CP_RB0_RPTR"][1]
        busy.append(bool(s["GRBM_STATUS"][1] & 0x80000000))
        stat.append(s["CP_STAT"][1])
        faults += [s[r][1] for r in FAULT_STATUS]
        print("sample %d: CP_RB0_BASE 0x%08x (ring 0x%X)  WPTR 0x%x  RPTR 0x%x  GRBM_STATUS 0x%08x  CP_STAT 0x%08x  CP_ME_CNTL 0x%08x  CP_MEC_CNTL 0x%08x  RLC_CNTL 0x%08x" % (
            n, s["CP_RB0_BASE"][1], s["CP_RB0_BASE"][1] << 8, s["CP_RB0_WPTR"][1], s["CP_RB0_RPTR"][1],
            s["GRBM_STATUS"][1], s["CP_STAT"][1], s["CP_ME_CNTL"][1], s["CP_MEC_CNTL"][1], s["RLC_CNTL"][1]))
        print("          stalled: CP_STALLED_STAT1=0x%08x CP_STALLED_STAT2=0x%08x CP_STALLED_STAT3=0x%08x  fault status: %s" % (
            s["CP_STALLED_STAT1"][1], s["CP_STALLED_STAT2"][1], s["CP_STALLED_STAT3"][1],
            " ".join("%s=0x%08x" % (r, s[r][1]) for r in FAULT_STATUS)))
    if not armed:
        print("FAIL CP_RB0_BASE is zero, the CP ring was never armed")
        return 1
    failed = [g for g in guest if FAILURE.search(g)]
    init = [(m.group(1), m.group(2), m.string) for g in guest for m in [HW_INIT.search(g)] if m]
    # A failure of another block's init is not the GFX wedge, whatever the samples read: the
    # log names the class.
    other = [i for i in init if i[0] != GFX_BLOCK]
    wedge = all(busy) and equal and all(v == WEDGE_CP_STAT for v in stat) and not other
    stalled = armed and all(busy) and not any(faults) and not other
    outcome = None
    if wedge and failed:
        outcome = "wedge reproduced"
        print("outcome: wedge reproduced. The driver's CP consumed its ring, reports busy with the hang's signature, and the driver logged its ring test's failure.")
        for line in failed[:3]:
            print("  " + line[:160])
    elif wedge:
        print("FAIL the bus is wedged but the driver logged no ring-test failure; the evidence does not name an outcome")
        return 1
    elif not any(busy) and not any(faults) and not failed:
        outcome = "working"
        print("outcome: working. The driver's CP is started, idle and fault-free.")
    elif stalled and failed:
        outcome = "stalled"
        print("outcome: stalled. The CP accepted the ring and did not retire it before the "
              "driver's test gave up; no scratch write landed.")
        print("  WPTR 0x%x RPTR 0x%x CP_STAT 0x%08x" % (
            samples[-1]["CP_RB0_WPTR"][1], samples[-1]["CP_RB0_RPTR"][1], samples[-1]["CP_STAT"][1]))
    elif init and any(FATAL.search(g) for g in guest):
        block, code, line = init[0]
        stamp = KMSG_TIME.search(line)
        outcome = "init failed: %s (%s)%s" % (
            INIT_CLASS.get(block, block), code, " at %.3f s" % float(stamp.group(1)) if stamp else "")
        print("outcome: %s. The driver's %s block failed its init and the guest aborted the GPU "
              "init; the GFX CP samples name no wedge. The ring-test line follows when the capture "
              "carries it." % (outcome, block))
        for line in failed[:3]:
            print("  " + line[:160])
    else:
        print("FAIL the evidence is not self-consistent: busy=%s equal=%s CP_STAT=%s faults=%s failure=%s" % (
            busy, equal, ["0x%08x" % v for v in stat], ["0x%08x" % v for v in faults], bool(failed)))
        return 1
    live = [g for g in guest if "status=connected" in g and "enabled=enabled" in g]
    print("guest connectors: %s" % ("; ".join(live) or "none connected and enabled"))
    if outcome == "working" and not live:
        print("FAIL a working reference must report a connector connected and enabled")
        return 1
    if outcome == "working":
        if not digests:
            print("FAIL a working outcome needs the binary's digest (qemu-sha256)")
            return 1
        if any("DMAR" in l for l in journal):
            print("FAIL a working outcome needs a clean host IOMMU log")
            return 1
        rung = any("reset_rung" in t for t in traces)
        if rung:
            print("reset-path witness: the QEMU trace event reset_rung")
        elif step_log:
            ok_witness, why = step_witness(step_log, step_line)
            print("reset-path witness: %s" % why)
            if not ok_witness:
                print("FAIL a working outcome needs a reset-path witness the judge can accept: %s" % why)
                return 1
        else:
            print("FAIL a working outcome needs a reset-path witness: the reset_rung trace event, or the "
                  "launcher's step log given by --step-log and --step-line")
            return 1
    signal = [g for g in glkvm if "No HDMI signal" not in g]
    print("glkvm: %s" % (" ".join(signal)[:300] if glkvm else "no observation"))
    if outcome == "working" and not signal:
        print("FAIL the GLKVM observation is missing or reports no HDMI signal")
        return 1
    print("outcome class: %s" % ("pass" if outcome == "working" else "failure"))
    print("ok: the reference evidence is self-consistent and names its outcome")
    wanted = {"not-working": ("wedge reproduced", "stalled", "init failed")}
    ok = (outcome.startswith(expect) if expect not in wanted
          else any(outcome.startswith(w) for w in wanted[expect]))
    if expect != "any" and not ok:
        print("FAIL the outcome is %s; %s was expected" % (outcome, expect))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
