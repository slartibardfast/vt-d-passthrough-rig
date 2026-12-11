"""pre-start-reset.sh on a fake sysfs tree: the decision tree, the log, and the refusals.

The step is the reviewer's branch table (plan/0011#put-the-reset-in-the-launcher-s-pre-start-path),
so each fake shape stands for one row of it and the test asserts the branch named in the log. The
host suspends: forbidden outright, because the machine is shared. No branch of the step puts it to
sleep and no test needs a stub for one, since the source itself is asserted free of any suspend
command. The write is asserted to be the untraced proven command, because the 250 ms gap before the
SMC halt is the property the step exists to keep (reset-executor-findings.md §5).
"""
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
FAKE = RIG / "fake-hawaii-sysroot.py"
STEP = RIG / "pre-start-reset.sh"
REGS = json.load(open(RIG / "regs-hawaii.json"))
BDF = "0000:02:00.0"
CFG_RESET_OFF = 0x7C
OFFSETS = {r["name"]: int(r["off"], 16) for r in REGS["regs"] if "off" in r}


def build(tmp_path, *options):
    root = tmp_path / ("root-%s" % "-".join(options) if options else "root")
    subprocess.run([sys.executable, str(FAKE), str(root), *options], check=True,
                   stdout=subprocess.DEVNULL)
    return root


def cfg_bytes(root, off, n=4):
    with open(dev_path(root) / "config", "rb") as f:
        f.seek(off)
        return f.read(n)


def bar5(root, off):
    with open(dev_path(root) / "resource5", "rb") as f:
        f.seek(off)
        return struct.unpack("<I", f.read(4))[0]


def dev_path(root):
    return root / "sys/bus/pci/devices" / BDF


def run_step(root, tmp_path, extra=(), env=None, tag="x", reset="legacy"):
    """One step run against a fake tree, with its own log.

    The log is per tag on purpose: a loop over several shapes must not read an earlier run's line
    as this run's. There is no suspend marker to hand the step, because nothing in it suspends.
    The branch-table cases ask for `--reset legacy` by name, because the default is the universal
    reset (`call/0048`); a case that passes `reset=None` runs without the flag.
    """
    log = tmp_path / ("log-%s.jsonl" % tag)
    import os
    run_env = dict(os.environ)
    run_env.setdefault("PRE_START_COMPLETE_MS", "60")
    run_env.update(env or {})
    mode = ("--reset", reset) if reset else ()
    proc = subprocess.run([str(STEP), "--sysfs-root", str(root), "--log", str(log), *mode, *extra],
                          capture_output=True, text=True, timeout=180, env=run_env)
    entries = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
    return proc, (entries[-1] if entries else None)


@pytest.mark.parametrize("options,branch,exit_code", [
    ((), "reset", 0),
    (("--smc-stopped",), "release-reset", 0),
    (("--smc-rom",), "rom-no-firmware", 5),
    (("--unposted",), "boot", 0),
    (("--baco-fresh",), "boot", 0),
    (("--smc-index-dead",), "dead-card", 4),
    (("--mmio-dead",), "dead-card", 4),
    (("--card-gone",), "dead-card", 4),
])
def test_each_shape_takes_its_registered_branch(tmp_path, options, branch, exit_code):
    root = build(tmp_path, *options)
    proc, entry = run_step(root, tmp_path)
    assert proc.returncode == exit_code, proc.stderr
    assert entry is not None, "every run must write a log line"
    assert entry["branch"] == branch
    assert entry["exit"] == exit_code


def test_the_posted_test_is_amdgpu_s_cik_scratch_not_the_memsize_witness(tmp_path):
    """pre-registered 2026-12-09 (baco-specimen-20261209's replay): POSTED is read from
    BIOS_SCRATCH_7 bit 0x200, the arm amdgpu_device_need_post runs for Bonaire and later.
    The post-BACO bytes (CONFIG_MEMSIZE nonzero from a guest's option ROM, scratch clear
    from BACO's clean table) therefore read unposted and take the boot arm, while the real
    X1 read (scratch `0x00120300`, bit 9 set) keeps refusing. The old memsize reading stays
    in the log beside it, and the disagreement between the two predicates is visible as
    POSTED differing from the probe's own `posted` field."""
    root = build(tmp_path, "--baco-fresh")
    proc, entry = run_step(root, tmp_path, tag="baco")
    assert proc.returncode == 0 and entry["branch"] == "boot", proc.stderr
    assert entry["before"]["config_memsize"] == "0x40000000", entry["before"]
    assert entry["before"]["asic_init_complete"] is False
    assert entry["before"]["posted"] is True, "the memsize witness keeps its old meaning"
    root = build(tmp_path, "--smc-rom")
    proc, entry = run_step(root, tmp_path, tag="smc-rom")
    assert proc.returncode == 5 and entry["branch"] == "rom-no-firmware", proc.stderr
    assert entry["before"]["asic_init_complete"] is True, entry["before"]
    assert entry["before"]["posted"] is True


def test_no_branch_suspends_the_host():
    """The machine is shared, so the prohibition lives in the source, not in a test's stub."""
    src = (RIG / "pre-start-reset.sh").read_text()
    for forbidden in ("rtcwake", "systemctl suspend", "pm-suspend", "/proc/acpi/sleep",
                      "echo mem >", "--suspend-cmd", "do_s3"):
        assert forbidden not in src, "the step still carries a suspend path: %s" % forbidden


def test_a_refusal_names_the_one_recovery_left(tmp_path):
    """A card the step cannot prepare stops here, and the remedy has to name its means."""
    root = build(tmp_path, "--smc-rom")
    proc, entry = run_step(root, tmp_path, tag="refusal")
    assert proc.returncode == 5, proc.stderr
    assert "cold boot" in proc.stderr and "PSU off" in proc.stderr, proc.stderr
    assert entry["branch"] == "rom-no-firmware"


def test_the_unposted_card_boots_without_a_write(tmp_path):
    """call/0038: the direct-boot branch is the whole of it, so the step must stay its hands."""
    root = build(tmp_path, "--unposted")
    before = cfg_bytes(root, CFG_RESET_OFF)
    proc, entry = run_step(root, tmp_path, tag="boot")
    assert proc.returncode == 0 and entry["branch"] == "boot"
    assert [a["cmd"] for a in entry["actions"]] == ["probe"]
    assert cfg_bytes(root, CFG_RESET_OFF) == before
    assert entry["completion"] is None, "nothing was written, so there is nothing to complete"


def test_no_running_shape_puts_the_host_to_sleep(tmp_path):
    for options in ((), ("--smc-stopped",), ("--unposted",)):
        root = build(tmp_path, *options)
        _, entry = run_step(root, tmp_path, tag="sleep-" + (options[0] if options else "live"))
        assert not any("rtcwake" in a["cmd"] for a in entry["actions"])
        assert not any("suspend" in a["cmd"] for a in entry["actions"])


def test_the_write_is_the_untraced_proven_command(tmp_path):
    root = build(tmp_path)
    _, entry = run_step(root, tmp_path)
    writes = [a for a in entry["actions"] if a["cmd"].startswith("reset ")]
    assert len(writes) == 1 and writes[0]["exit"] == 0, entry["actions"]
    assert writes[0]["cmd"].startswith("reset --scope gfx"), writes
    assert "--pc-trace" not in json.dumps(entry["actions"])
    assert entry["scope_at_write"] == "gfx"
    assert entry["poll_ffffffff_reads"] == 0


def test_the_sentinel_is_marked_polled_and_put_back(tmp_path):
    """call/0039: the completion witness needs a mark, and a mark left behind lies to the next row."""
    root = build(tmp_path)
    offs = [OFFSETS["SCRATCH_REG0"], OFFSETS["SCRATCH_REG1"]]
    before = [bar5(root, off) for off in offs]
    _, entry = run_step(root, tmp_path)
    cmds = [a["cmd"] for a in entry["actions"]]
    assert any(c.startswith("snap --mark") for c in cmds), cmds
    assert any(c.startswith("unmark --pre") for c in cmds), cmds
    assert cmds.index("probe") == 0 and cmds[-1] == "probe", "the state is read either side of the lot"
    assert [bar5(root, off) for off in offs] == before, "the unmark must restore what the mark wrote"
    comp = entry["completion"]
    assert comp and comp["sentinel"] == "SCRATCH_REG0", comp
    assert comp["period_ms"] == 1 and comp["samples"] > 0, comp
    assert comp["sampled_ms"] > 0, "the report says how long it sampled for"
    assert set(comp) >= {"sentinel_cleared_ms", "mc_run_clear_ms", "both_cleared_ms", "timed_out"}, comp


def test_a_dead_card_is_refused_without_a_write(tmp_path):
    for options in (("--card-gone",), ("--mmio-dead",)):
        root = build(tmp_path, *options)
        before = cfg_bytes(root, CFG_RESET_OFF)
        proc, entry = run_step(root, tmp_path, tag="dead-" + options[0].strip("-"))
        assert proc.returncode == 4
        assert entry["branch"] == "dead-card"
        assert cfg_bytes(root, CFG_RESET_OFF) == before
        assert all(a["cmd"] != "reset --scope gfx" for a in entry["actions"])


def test_the_step_marks_no_sentinels(tmp_path):
    root = build(tmp_path)
    offs = [OFFSETS["SCRATCH_REG0"], OFFSETS["SCRATCH_REG1"]]
    before = [bar5(root, off) for off in offs]
    run_step(root, tmp_path)
    assert [bar5(root, off) for off in offs] == before


def test_the_log_names_the_state_read_on_both_sides_of_the_action(tmp_path):
    root = build(tmp_path)
    _, entry = run_step(root, tmp_path)
    for key in ("ts", "branch", "exit", "before", "actions", "after", "halted_ms", "tool",
                "rig_commit"):
        assert key in entry, key
    for key in ("posted", "smc_clock_on", "smc_firmware", "smc_dead_index", "mmio_live",
                "config_id_after"):
        assert key in entry["before"], key
        assert key in entry["after"], key
    assert entry["before"]["smc_firmware"] is True
    assert entry["after"]["smc_clock_on"] is False, "the sequence's tail leaves the SMC halted"
    assert entry["tool"].endswith("hawaii_cfg_reset.py"), "the tool field must name the tool driven"
    assert entry["halted_ms"] is not None and entry["halted_ms"] < 5 * 60 * 1000


def test_a_release_that_does_not_take_refuses_the_boot(tmp_path):
    """The release row's refusal, driven by a tool whose smc-start refuses.

    A release that returns firmware is the `--smc-stopped` case above; a release that does not
    take, for any reason, must stop the boot here and must never write the config. There is no
    fall-through any more: the suspend it used to reach is forbidden, and the refusal names the
    recovery that is left.
    """
    root = build(tmp_path, "--smc-stopped")
    tool = tmp_path / "stub" / "hawaii_cfg_reset.py"
    tool.parent.mkdir()
    src = (RIG / "hawaii_cfg_reset.py").read_text()
    patched = src.replace('        {"probe": mode_probe,',
                          '        def _release_refused(a, rep):\n'
                          '            raise Refused("stub: the release did not take")\n'
                          '        {"probe": mode_probe,', 1)
    patched = patched.replace('"smc-halt": mode_smc_halt, "smc-start": mode_smc_start,',
                              '"smc-halt": mode_smc_halt, "smc-start": _release_refused,', 1)
    assert patched.count("_release_refused") == 2, "the stub did not land in the tool copy"
    tool.write_text(patched)
    before = cfg_bytes(root, CFG_RESET_OFF)
    proc, entry = run_step(root, tmp_path, env={"PRE_START_TOOL": str(tool)})
    assert proc.returncode == 5, proc.stderr
    assert entry["branch"] == "smc-start-failed"
    assert "cold boot" in proc.stderr, proc.stderr
    releases = [a for a in entry["actions"] if a["cmd"].startswith("smc-start")]
    assert releases and releases[0]["exit"] == 2
    assert all(a["cmd"] != "reset --scope gfx" for a in entry["actions"])
    assert cfg_bytes(root, CFG_RESET_OFF) == before


def test_the_launcher_announces_the_run_before_it_touches_the_card():
    """The runner waits for the launcher's run-directory line and kills the launch when it does not come.

    A step that acts on the card before that line is announced is therefore acted on inside the window
    where a runner gives up, and the kill reaches the shell while the step is already writing. The order
    of the launcher's own lines is the property, and it is asserted here because no offline test can
    start a QEMU to observe it.
    """
    body = (RIG / "run-linux-reference.sh").read_text()
    announced = body.index(r"printf 'run directory: %s\n'")
    step = body.index('"$RIG/pre-start-reset.sh"')
    guards = body.index('guest-running.sh" check')
    started = body.index('"${QEMU[@]}" > "$RUN/qemu-stdout.log"')
    assert guards < announced, "the no-holder guards must run before the step"
    assert announced < step, "the run directory must be announced before the step can write"
    assert step < started, "the step must finish before QEMU is started"


def test_an_unfinished_reset_is_retried_once_and_then_refused(tmp_path):
    """Brief v4's rule, exercised on a card that cannot complete.

    The fake models no reset, so with the watch on every cycle reads `completed: false`. That is the
    honest way to drive the rule offline: the expectation is the sequence, not a passing verdict. The
    suspend the rule used to end on is forbidden, so the sequence now ends at a refusal, and the boot
    does not start on a card the witnesses say was never reset.
    """
    root = build(tmp_path)
    proc, entry = run_step(root, tmp_path, tag="watch",
                           env={"PRE_START_WATCH": "1", "PRE_START_HOLD": "gated:20:120"})
    assert proc.returncode == 5, proc.stderr
    assert entry["watch"] == "1"
    assert entry["completed"] is False
    assert entry["hold"] == {"mode": "gated", "settle_ms": 20, "timeout_ms": 120}, entry["hold"]
    assert entry["branch"] == "reset-incomplete"
    cmds = [a["cmd"] for a in entry["actions"]]
    assert sum(1 for c in cmds if c.startswith("reset ")) == 2, cmds
    assert sum(1 for c in cmds if c.startswith("unmark")) == 2, "both attempts put their marks back"
    assert "cold boot" in proc.stderr, proc.stderr


def test_the_watch_off_path_stays_the_sequence_the_acceptance_run_used(tmp_path):
    root = build(tmp_path)
    proc, entry = run_step(root, tmp_path, tag="nowatch")
    assert entry["watch"] == "0" and entry["completed"] is None
    assert entry["branch"] == "reset"
    assert sum(1 for a in entry["actions"] if a["cmd"].startswith("reset ")) == 1
    assert entry["completion"] and entry["completion"]["period_ms"] == 1, "the one-witness poll still runs"


def test_the_step_line_carries_its_own_witnesses(tmp_path):
    """The line is the witness, so it has to hold the values a reader would otherwise chase into a temp dir.

    The step's per-tool reports are written to a scratch directory the run does not keep. A row that
    pointed only at those files would be a pointer into nothing the next day.
    """
    root = build(tmp_path)
    proc, entry = run_step(root, tmp_path, tag="witnesses",
                           env={"PRE_START_WATCH": "1", "PRE_START_HOLD": "gated:20:120"})
    assert proc.returncode == 5 and entry["branch"] == "reset-incomplete", entry
    assert entry["work_dir"], "the row names where its reports were written"
    assert entry["first_sample_us"] is not None, entry
    wits = entry["completion_witnesses"]
    assert [w["id"] for w in wits][:2] == ["W0", "W1"], wits
    w1 = next(w for w in wits if w["id"] == "W1")
    assert w1["before"] == "0x5eed6f00", "the mark, read before the write, is on the line"
    assert w1["signal"] is True, w1
    assert entry["completion_bound"] in (True, False)


def test_the_step_checks_the_bar_registers_first_and_restores_them(tmp_path, monkeypatch):
    """The step's first act is the decode check: a card whose BARs lost the kernel's assignment reads as dead."""
    import struct
    root = build(tmp_path)
    dev = root / "sys/bus/pci/devices/0000:02:00.0"
    # give the fake a resource map whose fifth line says where BAR5 belongs, and zero the register
    (dev / "resource").write_text(
        "0x0000000de0000000 0x0000000defffffff 0x0\n0 0 0\n0x0000000df0000000 0x0000000df07fffff 0x0\n"
        "0 0 0\n0x000000000000d000 0x000000000000d0ff 0x0\n0x00000000efd00000 0x00000000efd3ffff 0x0\n"
        "0x00000000efd40000 0x00000000efd5ffff 0x0\n")
    cfg = bytearray((dev / "config").read_bytes())
    struct.pack_into("<I", cfg, 0x24, 0x00000000)
    (dev / "config").write_bytes(bytes(cfg))
    proc, entry = run_step(root, tmp_path, tag="barcheck")
    assert proc.returncode == 0, proc.stderr
    bc = entry.get("bar_check")
    assert bc and bc["checked"] is True, bc
    assert "BAR5" in bc["broken"], bc
    assert bc["restored"] is True, bc
    after = (dev / "config").read_bytes()
    assert struct.unpack_from("<I", after, 0x24)[0] == 0xEFD00000, hex(struct.unpack_from("<I", after, 0x24)[0])


def test_boot_only_never_writes_a_reset_and_releases_a_halted_smc(tmp_path):
    """A row's judged boot must be its first boot and still carry a witness, so boot-only releases and probes."""
    root = build(tmp_path, "--smc-stopped")
    proc, entry = run_step(root, tmp_path, tag="bootonly",
                           env={"PRE_START_BOOT_ONLY": "1"})
    assert proc.returncode == 0, proc.stderr
    assert entry["branch"] == "boot"
    assert entry["boot_only"] == "1"
    cmds = [a["cmd"].split(" ")[0] for a in entry["actions"]]
    assert "reset" not in cmds, cmds
    assert "smc-start" in cmds, "a halted SMC is released before the boot, because a boot does not restart it"


def test_the_step_can_be_the_ladder_row_itself(tmp_path):
    """A ladder row is the step's own reset: the three permitted reads, the pattern test, and the line carrying
    both, so the judged boot that follows is still the row's first boot."""
    root = build(tmp_path)
    proc, entry = run_step(root, tmp_path, tag="rung",
                              env={"PRE_START_RUNG": "1", "PRE_START_HOLD": "fixed:30"})
    assert proc.returncode == 0, proc.stderr
    assert entry["rung"] == "1"
    rw = entry.get("rung_watch") or {}
    assert rw.get("counter", {}).get("samples", 0) >= 10, rw
    assert "pattern_test" in entry and entry["pattern_test"], entry
    cmds = [a["cmd"] for a in entry["actions"]]
    assert any("--rung-watch" in c for c in cmds), cmds


def test_a_rung_can_keep_its_depth_snaps(tmp_path):
    """The row diffs its depth outside the window, so the step hands over the marked snap and a clean one."""
    root = build(tmp_path)
    snaps = tmp_path / "snaps"
    proc, entry = run_step(root, tmp_path, tag="snaps",
                              env={"PRE_START_RUNG": "1", "PRE_START_HOLD": "fixed:20",
                                   "PRE_START_SNAP_DIR": str(snaps)})
    assert proc.returncode == 0, proc.stderr
    names = sorted(p.name for p in snaps.iterdir())
    assert any(n.endswith("-dirty.json") for n in names), names
    assert any(n.endswith("-after.json") for n in names), names


def test_a_rung_reads_the_wide_tier_before_the_write(tmp_path):
    """The row's depth covers SDMA, MC, IH and display, so the pre-reset snap has to read that tier too."""
    root = build(tmp_path)
    snaps = tmp_path / "snaps"
    proc, entry = run_step(root, tmp_path, tag="tier2",
                              env={"PRE_START_RUNG": "1", "PRE_START_HOLD": "fixed:20",
                                   "PRE_START_REGS": str(RIG / "regs-hawaii.json"),
                                   "PRE_START_SNAP_DIR": str(snaps)})
    assert proc.returncode == 0, proc.stderr
    import json as _json
    dirty = next(p for p in snaps.iterdir() if p.name.endswith("-dirty.json"))
    report = _json.loads(dirty.read_text())
    assert report.get("regs_tier2"), "the dirty snap carries the wide tier"


def test_the_release_is_gated_on_a_stable_non_blank_image(tmp_path):
    """smc-start on a poisoned SMC would run whatever is there, so the image is checked first and logged."""
    root = build(tmp_path, "--smc-stopped")
    proc, entry = run_step(root, tmp_path, tag="image")
    assert proc.returncode == 0, proc.stderr
    img = entry.get("smc_image")
    assert img and img.get("stable") is True, entry
    assert img.get("blank_zero") is False and img.get("blank_ones") is False, img
    assert img.get("digest"), img
    cmds = [a["cmd"].split(" ")[0] for a in entry["actions"]]
    assert "smc-start" in cmds, cmds

def write_resource_map(root):
    """A map of zero ranges, so bar-check compares nothing and reports agree.

    The fake tree has no kernel resource map; the step's baco path always runs bar-check, and a
    missing map reads as "cannot compare", which the verify treats as a failure. A map of zero
    ranges is the file's own way of saying every range is absent, and its report is "checked" with
    no disagreement.
    """
    (dev_path(root) / "resource").write_text("0x0000000000000000 0x0000000000000000 0x0\n" * 7)


def stub_tool(tmp_path, baco_stuck=False, reset_fail=False):
    """A canned tool: it answers the baco path's modes from fixed reports.

    The step's orchestration is what this test asks about, so the chip's answers are canned; the
    real tool's own cycle is exercised by its own tests and by hardware.
    """
    stub = tmp_path / "stub-hawaii.py"
    stub.write_text('''#!/usr/bin/env python3
import json, os, sys
mode = sys.argv[1]
def opt(name):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None
out = opt("--out")
baco_stuck = BACO_STUCK
reset_fail = RESET_FAIL
state = os.path.join(os.path.dirname(os.path.abspath(__file__)), "halted")
def set_halted():
    open(state, "w").write("halted")
rep = {"mode": mode, "label": opt("--label")}
if mode == "probe":
    rep.update({"config_id_after": "1002:67b0", "mmio_live": True, "bif_reset_en": "0xabc906d8",
                "config_memsize": "0x00001000", "asic_init_complete": False, "posted": True,
                "smc_clock_on": not os.path.exists(state), "smc_firmware": False,
                "smc_pc_c": "0x00003254"})
elif mode == "snap":
    rep.update({"mmio_live": True, "bif_reset_en": "0xabc906d8", "smc_pc_c": "0x00003254",
                "regs": {"VM_CONTEXT0_CNTL": {"value": "0x00fffed8"},
                          "CRTC_CONTROL": {"value": "0x00400110"},
                          "MC_SEQ_SUP_CNTL": {"value": "0x00000000"},
                          "MC_VM_FB_LOCATION": {"value": "0x00000000"},
                          "CP_RB0_WPTR": {"value": "0x00000000"}}})
elif mode == "baco":
    rep.update({"in_baco_before": False, "in_baco_after": True if baco_stuck else False,
                "caps_before": {"baco_cntl": "0x00001f84"},
                "caps_after": {"baco_cntl": "0x0000004b" if baco_stuck else "0x00001f84"},
                "stages": [{"kind": "enter", "table": "gpio_tbl", "ok": not baco_stuck,
                            "elapsed_s": 0.0, "baco_cntl_after": "0x00001f84"}],
                "pwrgood_watch": {"samples": 2},
                "pwrgood_waits": [{"row": 1, "elapsed_s": 0.001, "bound_s": 5, "ok": True}],
                "verdict": ({"baco_refused": True, "failed_stage": "enter", "detail": {"row": 9}}
                            if baco_stuck else {"baco_completed": True})})
elif mode == "smc-start":
    rep.update({"started": True})
elif mode == "reset":
    set_halted()
    rep.update({"completion_watch": {"completed": not reset_fail}})
elif mode == "smc-halt":
    set_halted()
    rep.update({"halted": True, "clock_on_after": False})
elif mode == "unmark":
    rep.update({"unmark": {}})
if out:
    open(out, "w").write(json.dumps(rep))
print(json.dumps(rep))
'''.replace("BACO_STUCK", repr(baco_stuck)).replace("RESET_FAIL", repr(reset_fail)))
    return stub


def test_the_baco_flag_runs_the_universal_sequence(tmp_path):
    root = build(tmp_path)
    write_resource_map(root)
    stub = stub_tool(tmp_path)
    proc, entry = run_step(root, tmp_path, extra=("--reset", "baco"),
                           env={"PRE_START_TOOL": str(stub)}, tag="baco-ok")
    assert proc.returncode == 0, proc.stderr
    assert entry["branch"] == "baco", entry
    cmds = [a["cmd"] for a in entry["actions"]]
    for want in ("baco --baco-action cycle", "smc-halt", "snap --regs regs-hawaii.json",
                 "snap --tier2 --regs regs-hawaii.json", "probe"):
        assert any(c.startswith(want) for c in cmds), (want, cmds)
    assert entry["baco"]["verify"]["ok"] is True, entry["baco"]
    assert entry["baco"]["verify"]["core_fresh"] is True, entry["baco"]
    assert entry["baco"]["verify"]["smc_halted"] is True, entry["baco"]
    assert entry["baco"]["verify"]["audio_after"] == {"present": False}, entry["baco"]
    assert entry["baco"]["verify"]["smc_pc"]["before"] == "0x00003254", entry["baco"]
    assert entry["started"], entry


def test_the_baco_flag_falls_back_when_the_cycle_is_stuck(tmp_path):
    root = build(tmp_path)
    write_resource_map(root)
    stub = stub_tool(tmp_path, baco_stuck=True)
    proc, entry = run_step(root, tmp_path, extra=("--reset", "baco"),
                           env={"PRE_START_TOOL": str(stub)}, tag="baco-fallback")
    assert proc.returncode == 0, proc.stderr
    assert entry["branch"] == "baco-fallback", entry
    cmds = [a["cmd"] for a in entry["actions"]]
    assert any(c.startswith("smc-start") for c in cmds), cmds
    assert any(c.startswith("reset --scope gfx") for c in cmds), cmds
    assert entry["baco"]["fallback_rescued"] == "True", entry["baco"]
    assert entry["baco"]["verify"]["ok"] is True, entry["baco"]


def test_the_baco_flag_refuses_when_the_fallback_does_not_rescue(tmp_path):
    root = build(tmp_path)
    write_resource_map(root)
    stub = stub_tool(tmp_path, baco_stuck=True, reset_fail=True)
    proc, entry = run_step(root, tmp_path, extra=("--reset", "baco"),
                           env={"PRE_START_TOOL": str(stub)}, tag="baco-stuck")
    assert proc.returncode == 5, proc.stderr
    assert entry["branch"] == "baco-stuck", entry
    assert entry["exit"] == 5


def test_the_default_mode_is_the_universal_reset(tmp_path):
    root_default = build(tmp_path / "d")
    write_resource_map(root_default)
    root_baco = build(tmp_path / "b")
    write_resource_map(root_baco)
    _, default = run_step(root_default, tmp_path, tag="default", reset=None)
    _, baco = run_step(root_baco, tmp_path, tag="baco", reset="baco")
    assert default["branch"] == baco["branch"]
    assert default["branch"] not in ("reset", "release-reset"), "the default took the branch table"
    assert [a["cmd"].split()[0] for a in default["actions"]] == [a["cmd"].split()[0] for a in baco["actions"]]


def test_the_baco_halt_mode_halts_after_the_verify(tmp_path):
    root = build(tmp_path)
    write_resource_map(root)
    stub = stub_tool(tmp_path)
    proc, entry = run_step(root, tmp_path, extra=("--reset", "baco-halt"),
                           env={"PRE_START_TOOL": str(stub)}, tag="baco-halt")
    assert proc.returncode == 0, proc.stderr
    assert entry["branch"] == "baco", entry
    cmds = [a["cmd"] for a in entry["actions"]]
    assert any(c.startswith("smc-halt") for c in cmds), cmds
    assert entry["baco"]["halt"]["halted"] is True, entry["baco"]
    assert entry["baco"]["verify"]["ok"] is True, entry["baco"]


def test_the_passive_mode_reads_and_boots_without_a_write(tmp_path):
    root = build(tmp_path)
    stub = stub_tool(tmp_path)
    proc, entry = run_step(root, tmp_path, extra=("--reset", "passive"),
                           env={"PRE_START_TOOL": str(stub)}, tag="passive")
    assert proc.returncode == 0, proc.stderr
    assert entry["branch"] == "passive", entry
    assert [a["cmd"] for a in entry["actions"]] == ["probe"], entry["actions"]
