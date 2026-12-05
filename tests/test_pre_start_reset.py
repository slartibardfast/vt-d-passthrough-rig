"""pre-start-reset.sh on a fake sysfs tree: the decision tree, the log, and the refusals.

The step is the reviewer's branch table (plan/0011#put-the-reset-in-the-launcher-s-pre-start-path),
so each fake shape stands for one row of it and the test asserts the branch named in the log. The
suspend is stubbed by --suspend-cmd, so no test can sleep the machine. The write is asserted to be
the untraced proven command, because the 250 ms gap before the SMC halt is the property the step
exists to keep (reset-executor-findings.md §5).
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


def run_step(root, tmp_path, extra=(), env=None, tag="x"):
    """One step run, with its own log and its own suspend marker.

    The marker is per tag on purpose: a loop over several shapes must not read an earlier run's
    suspend as this run's.
    """
    log = tmp_path / ("log-%s.jsonl" % tag)
    marker = tmp_path / ("suspended-%s" % tag)
    import os
    run_env = dict(os.environ)
    run_env.setdefault("PRE_START_COMPLETE_MS", "60")
    run_env.update(env or {})
    proc = subprocess.run([str(STEP), "--sysfs-root", str(root), "--log", str(log),
                           "--suspend-cmd", "echo x >> %s" % marker, *extra],
                          capture_output=True, text=True, timeout=180, env=run_env)
    entries = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
    return proc, (entries[-1] if entries else None), marker.exists()


@pytest.mark.parametrize("options,branch,exit_code", [
    ((), "reset", 0),
    (("--smc-stopped",), "release-reset", 0),
    (("--smc-rom",), "s3", 0),
    (("--unposted",), "boot", 0),
    (("--smc-index-dead",), "dead-card", 4),
    (("--mmio-dead",), "dead-card", 4),
    (("--card-gone",), "dead-card", 4),
])
def test_each_shape_takes_its_registered_branch(tmp_path, options, branch, exit_code):
    root = build(tmp_path, *options)
    proc, entry, suspended = run_step(root, tmp_path)
    assert proc.returncode == exit_code, proc.stderr
    assert entry is not None, "every run must write a log line"
    assert entry["branch"] == branch
    assert entry["exit"] == exit_code
    assert suspended is (branch == "s3"), "only the suspend branch may sleep the machine"


def test_the_unposted_card_boots_without_a_suspend_or_a_write(tmp_path):
    """call/0038: the direct-boot branch is the whole of it, so the step must stay its hands."""
    root = build(tmp_path, "--unposted")
    before = cfg_bytes(root, CFG_RESET_OFF)
    proc, entry, suspended = run_step(root, tmp_path, tag="boot")
    assert proc.returncode == 0 and entry["branch"] == "boot"
    assert not suspended
    assert [a["cmd"] for a in entry["actions"]] == ["probe"]
    assert cfg_bytes(root, CFG_RESET_OFF) == before
    assert entry["completion"] is None, "nothing was written, so there is nothing to complete"


def test_only_the_s3_branch_suspends_the_host(tmp_path):
    for options in ((), ("--smc-stopped",), ("--unposted",)):
        root = build(tmp_path, *options)
        _, entry, suspended = run_step(root, tmp_path, tag="s3-" + (options[0] if options else "live"))
        assert not suspended
        assert not any("rtcwake" in a["cmd"] for a in entry["actions"])


def test_the_write_is_the_untraced_proven_command(tmp_path):
    root = build(tmp_path)
    _, entry, _ = run_step(root, tmp_path)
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
    _, entry, _ = run_step(root, tmp_path)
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
        proc, entry, suspended = run_step(root, tmp_path, tag="dead-" + options[0].strip("-"))
        assert proc.returncode == 4
        assert entry["branch"] == "dead-card"
        assert not suspended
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
    _, entry, _ = run_step(root, tmp_path)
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


def test_a_release_that_does_not_take_falls_through_to_s3(tmp_path):
    """The tree's "else S3" for the release row, driven by a tool whose smc-start refuses.

    A release that returns firmware is the `--smc-stopped` case above; a release that does not
    take, for any reason, must reach the same fall-through and must never write the config.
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
    proc, entry, suspended = run_step(root, tmp_path, env={"PRE_START_TOOL": str(tool)})
    assert proc.returncode == 0, proc.stderr
    assert entry["branch"] == "s3" and suspended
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


def test_an_unfinished_reset_is_retried_once_and_then_suspended(tmp_path):
    """Brief v4's rule, exercised on a card that cannot complete.

    The fake models no reset, so with the watch on every cycle reads `completed: false`. That is the
    honest way to drive the rule offline: the expectation is the sequence, not a passing verdict.
    """
    root = build(tmp_path)
    proc, entry, suspended = run_step(root, tmp_path, tag="watch",
                                      env={"PRE_START_WATCH": "1", "PRE_START_HOLD": "gated:20:120"})
    assert proc.returncode == 0, suspended
    assert entry["watch"] == "1"
    assert entry["completed"] is False
    assert entry["hold"] == {"mode": "gated", "settle_ms": 20, "timeout_ms": 120}, entry["hold"]
    assert entry["branch"] == "reset-incomplete-s3"
    cmds = [a["cmd"] for a in entry["actions"]]
    assert sum(1 for c in cmds if c.startswith("reset ")) == 2, cmds
    assert sum(1 for c in cmds if c.startswith("unmark")) == 2, "both attempts put their marks back"
    assert any("rtcwake" in c for c in cmds), cmds


def test_the_watch_off_path_stays_the_sequence_the_acceptance_run_used(tmp_path):
    root = build(tmp_path)
    proc, entry, _ = run_step(root, tmp_path, tag="nowatch")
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
    proc, entry, _ = run_step(root, tmp_path, tag="witnesses",
                              env={"PRE_START_WATCH": "1", "PRE_START_HOLD": "gated:20:120"})
    assert proc.returncode == 0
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
    proc, entry, _ = run_step(root, tmp_path, tag="barcheck")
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
    proc, entry, suspended = run_step(root, tmp_path, tag="bootonly",
                                      env={"PRE_START_BOOT_ONLY": "1"})
    assert proc.returncode == 0, suspended
    assert entry["branch"] == "boot"
    assert entry["boot_only"] == "1"
    cmds = [a["cmd"].split(" ")[0] for a in entry["actions"]]
    assert "reset" not in cmds, cmds
    assert "smc-start" in cmds, "a halted SMC is released before the boot, because a boot does not restart it"


def test_the_step_can_be_the_ladder_row_itself(tmp_path):
    """A ladder row is the step's own reset: the three permitted reads, the pattern test, and the line carrying
    both, so the judged boot that follows is still the row's first boot."""
    root = build(tmp_path)
    proc, entry, _ = run_step(root, tmp_path, tag="rung",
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
    proc, entry, _ = run_step(root, tmp_path, tag="snaps",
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
    proc, entry, _ = run_step(root, tmp_path, tag="tier2",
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
    proc, entry, suspended = run_step(root, tmp_path, tag="image")
    assert proc.returncode == 0, suspended
    img = entry.get("smc_image")
    assert img and img.get("stable") is True, entry
    assert img.get("blank_zero") is False and img.get("blank_ones") is False, img
    assert img.get("digest"), img
    cmds = [a["cmd"].split(" ")[0] for a in entry["actions"]]
    assert "smc-start" in cmds, cmds
