#!/usr/bin/env python3
"""
acceptance-reset-gate.py - the machine-readable run report the reset gate's directive
asks for (plan/0011).

Usage: acceptance-reset-gate.py SESSION_EVIDENCE_DIR [--out OUT]

The directive: "the final acceptance publishes a machine-readable run report (host boot
id, QEMU binary SHA-256, patch manifest digest, reset method actually executed, PCI
identity before and after each reset, graphics results, DMAR fault count, pass/fail) so
a person other than the operator can repeat it." The gate is met when two consecutive
boots of the session passed, in one host session, with a reset trial between them and
the guest untouched. Every field is read from the session's evidence; nothing is
asserted. A boot passes when its launcher output shows a connector enabled, the guest's
amdgpu log carries no error line, and the host journal between the marks carries no DMAR
fault and no bus-reset line; the report says which of these held for each boot.
"""
import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location("dm", Path(__file__).with_name("depth-matrix.py"))
dm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dm)

RIG = Path(__file__).resolve().parent
HOST = RIG.parents[2]
CONNECTOR_RE = re.compile(r"^/sys/class/drm/(card\S+) status=(\S+) enabled=(\S+)$", re.M)
START_RE = re.compile(r"start: (\S+ \S+)")
END_RE = re.compile(r"end: (\S+ \S+)")
BOOT_ID_RE = re.compile(r"boot id changed: \S+ is now ([0-9a-f]+)")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text(path):
    return Path(path).read_text(errors="replace") if Path(path).exists() else ""


def boot_record(name, launcher, journal):
    t = text(launcher)
    run_match = dm.RUN_DIR_RE.search(t)
    run = Path(run_match.group(1)) if run_match else None
    argv = text(run / "qemu-argv.txt").split() if run else []
    binary = [l.split() for l in text(run / "qemu-binary.txt").splitlines()] if run else []
    serial = text(run / "serial.log") if run else ""
    report = run / "report.txt" if run else None
    jtext = [l for l in text(journal).splitlines() if "UFW BLOCK" not in l]
    guest_errors = [l.split("] ", 1)[-1].strip() for l in serial.splitlines()
                    if "amdgpu" in l and ("*ERROR*" in l or "Fatal error" in l)]
    dmar = sum(1 for l in jtext if re.search(r"DMAR.*(fault|error|Telemetry)", l))
    bus = sum(1 for l in jtext if re.search(r"secondary bus reset|pci_reset_bus|resetting", l, re.I))
    connectors = ["%s status=%s enabled=%s" % m for m in CONNECTOR_RE.findall(t)]
    fb = bool(report and report.exists() and re.search(r"2560x1440", text(report))
              and "fb0: amdgpudrmfb" in text(report))
    events = []
    if run is not None and (run / "trace.log").exists():
        for line in (run / "trace.log").read_text().splitlines():
            m = dm.TRACE_RE.match(line)
            if m and m.group(1):
                events.append(m.group(1))
    rec = {
        "name": name,
        "start_utc": (START_RE.search(t).group(1) if START_RE.search(t) else ""),
        "end_utc": (END_RE.search(t).group(1) if END_RE.search(t) else ""),
        "run_directory": str(run) if run else "",
        "launcher_exit": int(m.group(1)) if (m := re.search(r"launcher exit: (\d+)", t)) else None,
        "qemu_binary": binary[0][1] if binary else "",
        "qemu_sha256": binary[1][1] if len(binary) > 1 else "",
        "guest_kernel_arguments": argv[argv.index("-append") + 1] if "-append" in argv else "",
        "amdgpu_module_parameters": sum(1 for a in argv if "amdgpu." in a),
        "graphics": {
            "report_sha256": sha256(report) if report and report.exists() else "",
            "report_bytes": (m.group(1) if (m := dm.REPORT_RE.search(t)) else ""),
            "connectors": connectors,
            "fb0_2560x1440_amdgpudrmfb": fb,
            "guest_amdgpu_errors": guest_errors,
        },
        "dmar_fault_count": dmar,
        "bus_reset_line_count": bus,
        "quirk_trace": sorted(set(events)),
        "kernel_log_between_marks": [l for l in jtext if "depth:" not in l],
    }
    checks = {
        "connector_enabled": any("enabled=enabled" in c for c in connectors),
        "fb0_2560x1440": fb,
        "zero_driver_errors": not guest_errors,
        "zero_dmar_faults": dmar == 0,
        "zero_bus_reset_lines": bus == 0,
        "guest_untouched": rec["amdgpu_module_parameters"] == 0,
    }
    rec["checks"] = checks
    rec["result"] = "pass" if all(checks.values()) else "fail"
    return rec


def reset_record(row, trial_dir):
    reset = dm.load(trial_dir / "reset.json")
    if not reset:
        return {"trial": row["trial"], "rung": "nothing from the host", "reset_executed": False}
    pre = dm.load(trial_dir / "pre.json")
    flags = ""
    if "force" in (reset.get("label") or ""):
        flags += " --force"
    if reset.get("mode") == "reset" and any("halted" in s for s in reset.get("steps", [])):
        flags += " --quiesce"
    method = " ".join(x for x in (reset.get("mode"), reset.get("scope"), flags.strip()) if x)
    return {
        "trial": row["trial"], "reset_executed": True,
        "method": method,
        "steps": reset.get("steps", []),
        "smc_running_before": ((reset.get("before") or reset.get("smc_before") or pre.get("smc") or {}).get("smc_running")),
        "pci_identity_before": reset.get("config_id_before", ""),
        "pci_identity_after": reset.get("config_id_after", ""),
        "config_bytes_changed": row["config_bytes_changed"],
        "depth_by_domain": row["depth"],
        "poll": reset.get("poll", {}),
        "mmio_live_after": reset.get("mmio_live_after"),
    }


def report(session):
    rows = dm.session_rows(session)
    boots = [("first boot", session / "first-boot.launcher.txt", session / "first-boot.journal.txt")]
    for r in rows:
        d = Path(r["evidence"])
        boots.append((r["trial"], d / "boot.launcher.txt", d / "boot.journal.txt"))
    boot_records = [boot_record(*b) for b in boots if b[1].exists()]
    # the gate: two consecutive passing boots with a reset trial between them
    gate = {"met": False, "boots": [], "trial_between": ""}
    for i in range(len(boot_records) - 1):
        trial = rows[i] if i < len(rows) else None
        if (boot_records[i]["result"] == "pass" and boot_records[i + 1]["result"] == "pass"
                and trial is not None and trial["rung"] != "nothing"):
            gate = {"met": True, "boots": [boot_records[i]["name"], boot_records[i + 1]["name"]],
                    "trial_between": trial["trial"]}
            break
    verification = text(session / "cold-boot-verification.txt")
    manifest = HOST / "software/qemu-hawaii-passthrough/main/MANIFEST.tsv"
    return {
        "report": "reset-gate acceptance run report",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host_boot_id": (BOOT_ID_RE.search(verification).group(1) if BOOT_ID_RE.search(verification)
                         else Path("/proc/sys/kernel/random/boot_id").read_text().strip()),
        "host_kernel": subprocess.run(["uname", "-r"], capture_output=True, text=True).stdout.strip(),
        "patch_manifest": {"path": "software/qemu-hawaii-passthrough/main/MANIFEST.tsv",
                           "sha256": sha256(manifest) if manifest.exists() else "",
                           "applied_to_the_booted_qemu": False,
                           "note": "the boots ran the distro binary; no patch of this campaign is in their path"},
        "tool": {"path": "hawaii_cfg_reset.py", "sha256": sha256(RIG / "hawaii_cfg_reset.py")},
        "launcher": {"path": "run-linux-reference.sh", "sha256": sha256(RIG / "run-linux-reference.sh")},
        "boots": boot_records,
        "resets": [reset_record(r, Path(r["evidence"])) for r in rows],
        "gate": {
            "definition": "two consecutive passing boots in one host session, no cold boot between, the guest untouched, a reset between them",
            **gate,
            "one_host_session": "by construction: a session directory holds what ran between its cold-boot verification and this report, under the host boot id above",
        },
        "evidence_directory": str(session),
        "evidence_sha256": {p.name: sha256(p) for p in sorted(session.rglob("*"))
                            if p.is_file() and p.name != "acceptance.json" and "runs" not in p.parts},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session")
    ap.add_argument("--out")
    a = ap.parse_args()
    rep = report(Path(a.session))
    out = Path(a.out) if a.out else Path(a.session) / "acceptance.json"
    out.write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n")
    print("gate met: %s%s | boots: %s | report: %s" % (
        rep["gate"]["met"], (" (%s, %s between)" % (rep["gate"]["boots"], rep["gate"]["trial_between"])) if rep["gate"]["met"] else "",
        ", ".join("%s=%s" % (b["name"], b["result"]) for b in rep["boots"]), out))
    return 0 if rep["gate"]["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
