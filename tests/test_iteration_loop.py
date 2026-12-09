"""The iteration loop's contract, checked without booting anything.

What is testable here is the shape of a run: what `golden-build.sh` records about a golden,
what `run-experiment.sh` refuses, and what the command line it builds must and must not
contain. The boot itself is not in scope for a unit suite, and a test that launched QEMU
would be a second, unauthorized instrument boot disguised as a check.

Two laws are asserted rather than trusted, because both were broken in this campaign and
each breakage cost a measurement. The first: the seven input tools must drive the monitor
socket the launcher actually creates, not one from a checkout that no longer runs, since a
keystroke that reaches nothing reads exactly like a guest that is not responding. The
second: the volatile video device map must be written by the guest during the run, because
no offline read of an overlay can supply a key that never existed on disk.
"""

import hashlib
import json
import os
import re
import signal
import struct
import shutil
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEAD_SOCKET = "/home/dconnolly/xp64-rig/mon.sock"
SOCKET_TOOLS = ["sendkeys.py", "monq.py", "mon.py", "logon.py", "pickmenu.py", "typekey.py",
                "typepass.py"]

sys.path.insert(0, str(ROOT))
import channel_lint  # noqa: E402


def synthetic_raw(path, signature=0x28152ec4, partition_sectors=2048, size=1 << 20):
    """A raw image with just enough of an MBR to be identified, and nothing else."""
    body = bytearray(size)
    body[0x1B8:0x1BC] = struct.pack("<I", signature)
    entry = bytearray(16)
    entry[4:8] = struct.pack("<I", partition_sectors)
    entry[8:12] = struct.pack("<I", partition_sectors)
    body[0x1BE:0x1CE] = entry
    path.write_bytes(bytes(body))
    return signature, partition_sectors * 512


def run(cmd, *args, **kw):
    return subprocess.run([str(c) for c in cmd] + [str(a) for a in args],
                          capture_output=True, text=True, **kw)


@pytest.fixture
def golden_dir(tmp_path):
    raw = tmp_path / "os.raw"
    sig, offset = synthetic_raw(raw)
    out = tmp_path / "goldens"
    r = run([ROOT / "golden-build.sh", "--from", raw, "--to", out, "--name", "os"])
    assert r.returncode == 0, r.stderr
    manifest = json.loads((out / "os.json").read_text())
    return out, manifest, raw, sig, offset


def test_golden_build_produces_a_standalone_qcow2_and_records_its_identity(golden_dir):
    out, manifest, raw, sig, offset = golden_dir
    golden = Path(manifest["golden"])
    assert golden.exists()
    info = run(["qemu-img", "info", "--output=json", golden])
    assert json.loads(info.stdout)["format"] == "qcow2"
    # Standalone: a golden with a backing file is a pointer, and a pointer is not an image.
    assert json.loads(info.stdout).get("backing-filename") in (None, "")
    assert manifest["source"] == str(raw)
    assert manifest["source_identity"]["disk_signature"] == "0x%08x" % sig
    assert manifest["source_identity"]["partition_offset"] == offset
    assert re.fullmatch(r"[0-9a-f]{64}", manifest["sha256"])
    assert manifest["bytes"] == golden.stat().st_size > 0


def test_golden_build_refuses_to_replace_an_existing_golden(golden_dir):
    out, _, raw, _, _ = golden_dir
    r = run([ROOT / "golden-build.sh", "--from", raw, "--to", out, "--name", "os"])
    assert r.returncode == 2
    assert "exists" in r.stderr.lower() or "exists" in r.stdout.lower()


def test_golden_build_refuses_a_missing_source(tmp_path):
    r = run([ROOT / "golden-build.sh", "--from", tmp_path / "nope.raw", "--to",
             tmp_path / "g", "--name", "os"])
    assert r.returncode == 2


def test_run_refuses_to_boot_a_golden(golden_dir, tmp_path):
    """The golden is read-only shared state. Booting it is the defect the layering exists to stop."""
    out, manifest, _, _, _ = golden_dir
    golden = Path(manifest["golden"])
    r = run([ROOT / "run-experiment.sh", "--golden", golden, "--channel", golden,
             "--name", "x", "--dry-run"])
    assert r.returncode == 2
    assert "golden" in (r.stdout + r.stderr).lower()


def test_run_refuses_a_channel_that_is_the_golden(golden_dir):
    out, manifest, _, _, _ = golden_dir
    golden = Path(manifest["golden"])
    r = run([ROOT / "run-experiment.sh", "--golden", golden, "--channel", golden,
             "--name", "x", "--dry-run"])
    assert r.returncode == 2


def test_prepare_makes_an_overlay_and_a_private_channel_copy(golden_dir, tmp_path):
    out, manifest, _, _, _ = golden_dir
    channel = tmp_path / "gpudrv.img"
    synthetic_raw(channel, signature=0x0000aaaa, partition_sectors=2048, size=1 << 16)
    r = run([ROOT / "run-experiment.sh", "--golden", manifest["golden"], "--channel", channel,
             "--name", "probe", "--runs", tmp_path / "runs", "--prepare-only"])
    assert r.returncode == 0, r.stdout + r.stderr
    run_dir = Path(re.search(r"run directory: (\S+)", r.stdout).group(1))
    record = json.loads((run_dir / "run.json").read_text())
    overlay = Path(record["overlay"])
    assert overlay.exists()
    info = json.loads(run(["qemu-img", "info", "--output=json", overlay]).stdout)
    assert info["format"] == "qcow2"
    assert Path(info["backing-filename"]) == Path(manifest["golden"])
    # A run must not share a mutable channel with the next run.
    copy = Path(record["channel"])
    assert copy.exists() and copy != Path(channel)
    assert record["channel_sha256"] == run(["sha256sum", copy]).stdout.split()[0]
    assert record["golden_sha256"] == manifest["sha256"]
    assert record["outcome"] == "prepared"


def test_the_command_line_carries_writeback_and_never_the_forbidden_tools(golden_dir, tmp_path):
    out, manifest, _, _, _ = golden_dir
    channel = tmp_path / "gpudrv.img"
    synthetic_raw(channel, signature=0x0000aaaa, partition_sectors=2048, size=1 << 16)
    r = run([ROOT / "run-experiment.sh", "--golden", manifest["golden"], "--channel", channel,
             "--name", "shape", "--runs", tmp_path / "runs", "--dry-run"])
    assert r.returncode == 0, r.stdout + r.stderr
    plan = r.stdout
    assert "cache=writeback" in plan
    assert "format=qcow2" in plan
    assert str(tmp_path / "runs") in plan
    assert "mon.sock" in plan
    for forbidden in ("cache=unsafe", "savevm", "loadvm", "system_reset", "usb-host"):
        assert forbidden not in plan, "%s must not appear in a run's plan" % forbidden


def test_the_launch_goes_through_the_one_launcher(golden_dir, tmp_path):
    """Rule: boots come from start-boot-detached.sh. A second launch path is a second QEMU."""
    src = (ROOT / "run-experiment.sh").read_text()
    assert "start-boot-detached.sh" in src
    assert "qemu-system-x86_64" not in src, "run-experiment.sh must not build its own QEMU line"


def test_evidence_collection_names_the_files_a_run_owes(golden_dir, tmp_path):
    """The guest writes its evidence into %SystemRoot%; the host reads it off the overlay."""
    tree = tmp_path / "tree"
    (tree / "WINDOWS").mkdir(parents=True)
    (tree / "WINDOWS" / "devicemap.txt").write_text("HKEY_LOCAL_MACHINE\\HARDWARE\\DEVICEMAP\\VIDEO\n")
    r = run([ROOT / "run-experiment.sh", "--list-evidence", tree])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WINDOWS/devicemap.txt" in r.stdout


def test_evidence_collection_reports_an_absent_capture_as_owed(golden_dir, tmp_path):
    tree = tmp_path / "tree"
    (tree / "WINDOWS").mkdir(parents=True)
    r = run([ROOT / "run-experiment.sh", "--list-evidence", tree])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "devicemap.txt" in r.stdout
    assert "absent" in r.stdout.lower()


@pytest.mark.parametrize("tool", SOCKET_TOOLS)
def test_an_input_tool_drives_the_socket_the_launcher_creates(tool):
    src = (ROOT / tool).read_text()
    assert DEAD_SOCKET not in src, "%s still points at a checkout that no longer runs" % tool
    assert "mon.sock" in src
    # The launcher's path is this directory's mon.sock: start-boot-detached.sh removes
    # "$RIG/mon.sock" and run-driver.sh binds MON to it by default.
    assert re.search(r"__file__.*mon\.sock", src, re.S), "%s must derive the socket from its own tree" % tool


def test_monq_reports_the_resolved_socket(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    import importlib
    monq = importlib.import_module("monq")
    assert Path(monq.SOCK) == ROOT / "mon.sock"


def test_the_launcher_holds_the_socket_path_both_sides_agree_on():
    launcher = (ROOT / "start-boot-detached.sh").read_text()
    driver = (ROOT / "run-driver.sh").read_text()
    assert 'rm -f "$RIG/mon.sock"' in launcher
    assert 'MON=${MON:-$RIG/mon.sock}' in driver


def test_the_frames_come_from_the_feed_and_not_from_a_console_that_does_not_exist():
    """QEMU answers `There is no console to take a screendump from` for a passthrough GPU.

    The loop asked it once a minute through every hold of every run this campaign has taken, and
    every answer was that error, so the per-minute artifacts proved only that the question was
    asked. The feed is the instrument, it needs the operator's credential, and an absent credential
    has to be recorded rather than discovered later by someone wondering whether a frame was missed.
    """
    src = (ROOT / "run-experiment.sh").read_text()
    assert "screendump" not in src, "the dead instrument is still wired into the hold"
    assert "feed-capture.py" in src and "--bind-snapshot" in src
    assert "${GLKVM_PASS:-}" in src, "the credential gates the capture from the environment"
    assert "frames=unattempted" in src, "a run without the credential says so in its own record"
    assert 'kill "$FEED_PID"' in src and 'kill "$FEED_BROWSER"' in src, \
        "a browser left on the DevTools port would collide with the next run"


def test_the_guest_writes_the_slot_list_that_names_the_console_during_the_run():
    """`control-video.txt` is the witness the display-path line reads, so it is collected like one."""
    for hook in sorted((ROOT / "install-channel").glob("startup-hook*.bat")):
        src = hook.read_text(encoding="utf-8")
        assert r'reg query "HKLM\SYSTEM\CurrentControlSet\Control\Video" /s' in src, hook.name
        assert "control-video rc=%ERRORLEVEL%" in src, "%s writes no rc line for its own capture" % hook.name
    loop = (ROOT / "run-experiment.sh").read_text()
    assert '"WINDOWS/control-video.txt"' in loop, "the read-back would leave the witness on the disk"


def test_the_guest_writes_the_volatile_video_map_during_the_run():
    """HARDWARE is volatile: an offline read of an overlay cannot produce it, so the guest must."""
    hook = (ROOT / "install-channel" / "startup-hook.bat").read_text(encoding="utf-8", errors="replace")
    assert re.search(r"DEVICEMAP\\VIDEO", hook), "the logon hook must capture the video device map"
    assert "%SystemRoot%" in hook, "it must land on the system volume, which is inside the overlay"
    offenders = channel_lint.offending_letters(hook)
    assert offenders == [], "the hook names boot-chosen letters: %s" % offenders
    assert channel_lint.lines_that_are_not_batch(hook) == []


def test_the_runner_waits_for_the_guest_to_end_the_run():
    """The host waits on the guest exiting, never on a FAT volume lagging behind it."""
    src = (ROOT / "run-experiment.sh").read_text()
    assert re.search(r'"\$RIG/guest-running\.sh" wait "\$TIMEOUT"', src)
    assert re.search(r'"\$RIG/guest-running\.sh" stop', src), "a guest that cannot shut down must be stopped and recorded"
    assert "timeout-killed" in src


def _fake_named_like_qemu(tmp_path):
    """A live process whose kernel name is what a running QEMU's comm truncates to.

    Two runner facts made this harder than it looks. `/bin/sleep` on the Ubuntu image is a
    symlink into the coreutils multicall binary, so a copy of it inspects its own argv[0],
    reports `coreutils: unknown program 'qemu-system-x86_64'`, and exits at once. And a shell
    started with `-c` and a single command is replaced by that command, so the process turns
    into `sleep` and the name the guard is looking for disappears. A copy of /bin/sh running
    `sleep 60 & wait` keeps the name, stays alive, and dies on TERM. It gets its own process
    group so the cleanup can take the child with it rather than orphaning a sleep.
    """
    fake = tmp_path / "qemu-system-x86_64"
    shutil.copy("/bin/sh", fake)
    proc = subprocess.Popen([str(fake), "-c", "sleep 60 & wait"], start_new_session=True)
    time.sleep(0.4)
    assert proc.poll() is None, "the stand-in died at once, so it proves nothing about the guard"
    return proc


def test_a_guest_named_process_refuses_the_golden_build_and_a_mention_does_not(tmp_path):
    raw = tmp_path / "os.raw"
    synthetic_raw(raw)
    out = tmp_path / "goldens"

    proc = _fake_named_like_qemu(tmp_path)
    try:
        time.sleep(0.5)
        r = run([ROOT / "golden-build.sh", "--from", raw, "--to", out, "--name", "guard"])
        assert r.returncode == 2, "a QEMU-named process must stop a golden being taken from an open disk"
        assert "QEMU" in r.stdout + r.stderr
    finally:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.wait()

    mention = subprocess.Popen(["/bin/bash", "-c", "exec sleep 30 # qemu-system-x86_64 -name xp64-driver"])
    try:
        time.sleep(0.5)
        r = run([ROOT / "golden-build.sh", "--from", raw, "--to", out, "--name", "guard"])
        assert r.returncode == 0, "a command line that only mentions the name is not a running guest"
    finally:
        mention.terminate()
        mention.wait()


def _without_tools(script, *args, tmp_path):
    """Run a rig script with an empty PATH, so a missing dependency has to surface as itself."""
    empty = tmp_path / "empty-path"
    empty.mkdir()
    return subprocess.run(["/bin/bash", str(ROOT / script), *[str(a) for a in args]],
                          capture_output=True, text=True, cwd=str(tmp_path),
                          env={"PATH": str(empty)})


def test_a_missing_qemu_img_is_named_as_a_package(tmp_path):
    raw = tmp_path / "os.raw"
    synthetic_raw(raw)
    r = _without_tools("golden-build.sh", "--from", raw, "--to", tmp_path / "g", "--name", "os",
                       tmp_path=tmp_path)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "qemu-img" in r.stderr and "qemu-utils" in r.stderr, r.stderr
    assert not (tmp_path / "g" / "os.json").exists(), "a failed conversion must record no golden"


def test_a_missing_qemu_img_stops_a_run_before_it_creates_anything(tmp_path):
    golden = tmp_path / "os.qcow2"
    golden.write_bytes(b"not really a qcow2, and the tool must not get this far")
    channel = tmp_path / "gpudrv.img"
    channel.write_bytes(b"channel")
    r = _without_tools("run-experiment.sh", "--golden", golden, "--channel", channel,
                       "--name", "x", "--prepare-only", tmp_path=tmp_path)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "qemu-img" in r.stderr and "qemu-utils" in r.stderr, r.stderr
    assert not (tmp_path / "work").exists()


def test_a_relative_golden_still_yields_an_overlay_that_backs_onto_it(tmp_path):
    """`qemu-img create -b` resolves a relative path against the new image's directory.

    The first real control run passed the golden as work/goldens/os.qcow2 and the overlay
    creation looked for it inside the run directory, so the boot died on a file that was plainly
    present. A test that always passes an absolute path could never have caught that.
    """
    golden = tmp_path / "goldens" / "os.qcow2"
    golden.parent.mkdir(parents=True)
    subprocess.run(["qemu-img", "create", "-f", "qcow2", str(golden), "64M"], check=True,
                   capture_output=True)
    channel = tmp_path / "gpudrv.img"
    channel.write_bytes(b"channel")
    runs = tmp_path / "work" / "runs"
    rel = os.path.relpath(golden, ROOT)
    r = subprocess.run([str(ROOT / "run-experiment.sh"), "--golden", rel, "--channel", str(channel),
                        "--name", "relpath", "--runs", str(runs), "--prepare-only", "--no-bootlog"],
                       capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    overlay = next(runs.glob("relpath-*/overlay.qcow2"))
    info = json.loads(subprocess.run(["qemu-img", "info", "--output=json", str(overlay)],
                                     capture_output=True, text=True, check=True).stdout)
    assert Path(info["backing-filename"]).resolve() == golden.resolve(), info


# --- the pre-start reset step and the huge-page policy (plan/0007#wire-the-reset-step-into-the-experiment-loop)
#
# The XP loop carries neither of the two host conditions the Linux reference boots under: the step
# that puts the card in a known state before QEMU is given it (call/0035), and the clause that keeps
# guest memory off huge pages for the boot (call/0022). Without them a boot changes the driver and
# the card state together, and its journal carries reason-0x0c PTE rejections that read as a wedge.
#
# Checks on the script's text rather than its behaviour are the ones about order, and they are the
# rig's standing answer for a property no offline test can observe: the real step writes to the card,
# and no test may start a QEMU. Everything with a separable body is run.

STEP_CALL = '"$RIG/pre-start-reset.sh"'
BOOT_CALL = '"$RIG/start-boot-detached.sh"'


def _after(source, needle):
    """`source` from the first occurrence of `needle` onward."""
    return source[source.index(needle):]


def _witness_block():
    """The python that copies the step's line into the run record, taken from the loop's own text."""
    tail = _after((ROOT / "run-experiment.sh").read_text(), STEP_CALL)
    match = re.search(r"<<'PY'\n(.*?)\nPY", tail, re.S)
    assert match, "no python block after the step call to copy the witness"
    return match.group(1)


def _run_witness_block(tmp_path, lines, before, record):
    """Drive the block against a fake step log and a fake run record."""
    log = tmp_path / "pre-start-reset.jsonl"
    log.write_text("".join(l + "\n" for l in lines))
    out = tmp_path / "run.json"
    out.write_text(json.dumps(record))
    body = tmp_path / "witness.py"
    body.write_text(_witness_block())
    return subprocess.run([sys.executable, str(body), str(log), str(before), str(out)],
                          capture_output=True, text=True), log, out


def test_the_loop_runs_the_step_after_the_guards_and_before_the_boot():
    """The step must act while nothing holds the device, and must finish before QEMU is given it."""
    src = (ROOT / "run-experiment.sh").read_text()
    guards = src.index('guest-running.sh" check')
    collector = src.index('kdc-running.sh" check')
    prepared = src.index("prepare || {")
    step = src.index(STEP_CALL)
    boot = src.index(BOOT_CALL)
    assert guards < step, "the step must not act on a card a running guest already holds"
    assert collector < step, "a live collector means this boot is not the rig's only one"
    assert prepared < step, "a run that the step refuses should still have named its run directory"
    assert step < boot, "the step must finish before QEMU is handed the device"


def test_the_loop_refuses_the_boot_when_the_step_refuses():
    """A non-zero step exit stops the launch: the card state is unknown, so the boot proves nothing."""
    between = _after((ROOT / "run-experiment.sh").read_text(), STEP_CALL)
    between = between[: between.index(BOOT_CALL)]
    assert re.search(r"STEP_CODE=\$[\?{]", between), "the step's exit code must be captured"
    refusal = re.search(r'\[ "\$STEP_CODE" -eq 0 \] \|\| \{.*?exit (\d+);?\s*\}', between, re.S)
    assert refusal, "the step's refusal must exit the run before the launcher is reached"
    assert int(refusal.group(1)) != 0, "a refused boot cannot exit clean"
    assert "refused" in between.lower()


def test_the_run_record_carries_the_step_line_and_its_digest(tmp_path):
    """The line is chosen by position, since the step appends exactly one per launch (call/0037)."""
    earlier = json.dumps({"branch": "reset", "actions": [{"cmd": "reset --scope gfx"}]})
    mine = json.dumps({"branch": "release-reset", "actions": [{"cmd": "smc-start"},
                                                              {"cmd": "reset --scope gfx"}]})
    proc, log, out = _run_witness_block(tmp_path, [earlier, mine], 1, {"outcome": "prepared"})
    assert proc.returncode == 0, proc.stderr
    record = json.loads(out.read_text())
    assert record["pre_start_reset"] == json.loads(mine)
    assert record["pre_start_reset_sha256"] == hashlib.sha256(mine.encode()).hexdigest()
    assert record["pre_start_reset_log"] == str(log)
    assert record["outcome"] == "prepared", "the record's own fields survive the copy"
    assert "release-reset" in proc.stdout, "the loop prints the branch it is booting on"


def test_a_missing_step_line_refuses_before_anything_is_recorded(tmp_path):
    """A witness that cannot be found is a refusal, and the run record must not claim one anyway."""
    record = {"outcome": "prepared"}
    proc, _, out = _run_witness_block(tmp_path, ['{"branch": "reset"}'], 4, record)
    assert proc.returncode != 0, "a step that exited clean without its line has not witnessed anything"
    assert "line 5" in proc.stderr, proc.stderr
    assert json.loads(out.read_text()) == record, "a refused witness must leave the record untouched"


def test_a_step_line_that_is_not_json_is_refused(tmp_path):
    """Half a line means the step died mid-write; the run must not inherit it as a witness."""
    proc, _, out = _run_witness_block(tmp_path, ['{"branch": "reset"'], 0, {"outcome": "prepared"})
    assert proc.returncode != 0
    assert "not JSON" in proc.stderr, proc.stderr


def test_the_loop_restores_the_huge_page_policy_on_exit(tmp_path):
    """Both branches' EXIT trap writes back the saved value; the sudo branch once wrote garbage."""
    src = (ROOT / "run-experiment.sh").read_text()
    for marker, expected in (("set=never (sudo)", "always"), (r"set=never\n", "madvise")):
        match = re.compile(r"trap '([^']+)' EXIT").search(src, src.index(marker))
        assert match, "no EXIT trap after: " + marker
        target = tmp_path / ("enabled-%s" % expected)
        target.write_text("never\n")
        script = 'sudo() { "$@"; }; THP_SAVED=%s; THP=%s; %s' % (expected, target, match.group(1))
        subprocess.run(["bash", "-c", script], check=True)
        assert target.read_text() == expected + "\n", marker


PROTOCOL_BEGIN = "# host-protocol:begin"
PROTOCOL_END = "# host-protocol:end"


def _protocol_block():
    """The host-configuration block, taken from the loop's own text so a test can run it."""
    src = (ROOT / "run-experiment.sh").read_text()
    start = src.index(PROTOCOL_BEGIN)
    body = src[start + len(PROTOCOL_BEGIN): src.index(PROTOCOL_END, start)]
    return body


def _fake_sysfs(tmp_path, gpu_driver="vfio-pci", audio_driver=None, reset_method="bus"):
    """A sysfs tree with the two functions, their drivers, and a reset_method that can be cleared."""
    sysfs = tmp_path / "sys"
    dev = lambda bdf: sysfs / "bus/pci/devices" / bdf  # noqa: E731
    for bdf in ("0000:02:00.0", "0000:02:00.1"):
        dev(bdf).mkdir(parents=True)
        (dev(bdf) / "driver_override").write_text("(null)\n")
    (dev("0000:02:00.0") / "reset_method").write_text((reset_method or "") + "\n")
    drivers = sysfs / "bus/pci/drivers"
    for name in filter(None, {gpu_driver, audio_driver}):
        (drivers / name).mkdir(parents=True, exist_ok=True)
    if gpu_driver:
        (dev("0000:02:00.0") / "driver").symlink_to(drivers / gpu_driver)
    if audio_driver:
        (dev("0000:02:00.1") / "driver").symlink_to(drivers / audio_driver)
    return sysfs


def _run_protocol_block(tmp_path, sysfs):
    """Run the block with the loop's own variables, a stubbed sudo, and amended fields logged."""
    amended = tmp_path / "amended.txt"
    prelude = ("amend() { printf '%s\\n' \"$*\" >> " + str(amended) + "; }\n"
               "sudo() { \"$@\"; }\nSYSFS_ROOT=" + str(sysfs) + "\n")
    script = tmp_path / "protocol.sh"
    script.write_text("set -uo pipefail\n" + prelude + _protocol_block())
    proc = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=60)
    return proc, amended.read_text() if amended.exists() else ""


def test_the_loop_sets_the_host_configuration_up_before_the_step_and_the_boot():
    """A bus reset after a guest has used this card costs the card, so the order is the property."""
    src = (ROOT / "run-experiment.sh").read_text()
    protocol = src.index(PROTOCOL_BEGIN)
    step = src.index(STEP_CALL)
    boot = src.index(BOOT_CALL)
    dry = src.index(r"printf 'dry run: prepared and planned")
    assert dry < protocol, "a dry run must not write to sysfs"
    assert protocol < step, "the bus-reset paths are closed before the step touches the card"
    assert step < boot, "and the card is in a known state before QEMU is handed it"


def test_an_open_reset_method_is_cleared_and_recorded(tmp_path):
    """`reset_method: bus` at VFIO open is a function reset on a card a guest has used."""
    sysfs = _fake_sysfs(tmp_path, reset_method="bus")
    proc, amended = _run_protocol_block(tmp_path, sysfs)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (sysfs / "bus/pci/devices/0000:02:00.0/reset_method").read_text().strip() == ""
    assert "protocol:" in proc.stdout, proc.stdout
    assert "protocol_reset_method=none" in amended, amended


def test_the_loop_issues_the_unbind_and_refuses_if_the_device_stays_bound(tmp_path):
    """The bus reset at VFIO close needs every function in the set, so .1 has to be off vfio-pci.

    A test tree has no kernel, so writing its `unbind` file removes no link. That makes this the
    stronger check rather than a weaker one: the block has to re-read the driver and refuse, because
    a loop that trusts its own write to `unbind` would boot with the bus reset at VFIO close still
    open, which is the path that cost this campaign a card.
    """
    sysfs = _fake_sysfs(tmp_path, audio_driver="vfio-pci")
    audio = sysfs / "bus/pci/devices/0000:02:00.1"
    unbind = sysfs / "bus/pci/drivers/vfio-pci/unbind"
    proc, _ = _run_protocol_block(tmp_path, sysfs)
    assert unbind.is_file(), "no unbind was issued for the audio function"
    assert unbind.read_text().strip() == "0000:02:00.1"
    assert (audio / "driver_override").read_text().strip() == "none"
    assert proc.returncode != 0, "the block must re-read the driver rather than trust its own write"
    assert "0000:02:00.1" in proc.stderr and "unbind" in proc.stderr


def test_a_driver_this_rig_does_not_know_is_left_alone_and_the_boot_is_refused(tmp_path):
    """Unbinding a driver the rig has no claim on is not this loop's act, so it asks instead."""
    sysfs = _fake_sysfs(tmp_path, audio_driver="snd_hda_intel")
    audio = sysfs / "bus/pci/devices/0000:02:00.1"
    proc, _ = _run_protocol_block(tmp_path, sysfs)
    assert proc.returncode != 0, "a bus-reset path is open, so the boot must not start"
    assert (audio / "driver").exists(), "the loop must not unbind a driver it does not know"
    assert "snd_hda_intel" in (proc.stdout + proc.stderr)
    for need in ("reset_method", "driver_override", "unbind"):
        assert need in proc.stderr, "the remedy has to name every command: %s" % need


def test_a_card_not_on_vfio_pci_refuses_the_boot(tmp_path):
    sysfs = _fake_sysfs(tmp_path, gpu_driver="amdgpu")
    proc, _ = _run_protocol_block(tmp_path, sysfs)
    assert proc.returncode != 0
    assert "0000:02:00.0" in (proc.stdout + proc.stderr)


def test_an_already_configured_host_is_written_to_not_at_all(tmp_path):
    """The second boot of a host session must be a no-op, since every write is a host act."""
    sysfs = _fake_sysfs(tmp_path, reset_method="")
    audio = sysfs / "bus/pci/devices/0000:02:00.1"
    before = (audio / "driver_override").read_text()
    proc, amended = _run_protocol_block(tmp_path, sysfs)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (audio / "driver_override").read_text() == before
    assert "protocol_reset_method=none" in amended and "protocol_audio_driver=none" in amended


def test_the_loop_reads_the_bars_after_the_machine_is_gone():
    """The protocol's after-exit check is what catches the BAR corruption that killed a card."""
    src = (ROOT / "run-experiment.sh").read_text()
    waited = src.index(r'"$RIG/guest-running.sh" wait')
    check = src.index('bar-check.py')
    collected = src.index("if collect; then")
    assert waited < check, "the check belongs after QEMU has exited, not before"
    assert check < collected, "and it is read before the overlay is attached for the read-back"
    assert "--dry-run" in src[check - 200: check + 200], "the after-exit check must not write"


def test_the_dry_run_announces_the_step_and_the_huge_page_policy(golden_dir, tmp_path):
    """A dry run must print what a real boot will do to the card and to the host's policy."""
    out, manifest, _, _, _ = golden_dir
    channel = tmp_path / "gpudrv.img"
    synthetic_raw(channel, signature=0x0000aaaa, partition_sectors=2048, size=1 << 16)
    r = run([ROOT / "run-experiment.sh", "--golden", manifest["golden"], "--channel", channel,
             "--name", "stepped", "--runs", tmp_path / "runs", "--dry-run"])
    assert r.returncode == 0, r.stdout + r.stderr
    plan = r.stdout.lower()
    assert "pre-start" in plan and "step" in plan, r.stdout
    assert "huge page" in plan or "hugepage" in plan, r.stdout
    assert "bus reset" in plan or "bus-reset" in plan, "the dry run has to say the host is configured"
    assert "restor" in plan, "the policy is set for the boot, not left set"


# QEMU's display device models. The launcher's array may name none of them: the card with `x-vga=on`
# is the one display device every boot of this campaign has had.
DISPLAY_MODELS = {"vga", "cirrus-vga", "vmware-svga", "qxl", "virtio-vga", "virtio-vga-gl",
                  "virtio-gpu", "virtio-gpu-gl", "secondary-vga", "ati-vga", "bochs-display", "ramfb"}


def launcher_array():
    """The tokens of the `QEMU=(...)` array in run-driver.sh, continuations joined."""
    driver = (ROOT / "run-driver.sh").read_text()
    return driver.split("QEMU=(", 1)[1].split("\n)", 1)[0].replace("\\\n", " ").split()


def test_the_launcher_boots_one_display_device_and_no_vga():
    """The card with `x-vga=on` is the only display device on the argv, and nothing said so.

    A `VEN_1234` devnode in the golden's `Enum` was read on 2026-12-08 as a std VGA on the bus, and a
    plan was cut to drop it from this array. The array had carried `-nodefaults` and no `-vga` since it
    was written: the device was a phantom the golden keeps from the topology it was installed in.
    """
    tokens = launcher_array()
    assert "-nodefaults" in tokens, "without it QEMU adds a default display device"
    assert "-vga" not in tokens, "a -vga flag would put a second display device on the bus"
    devices = [tokens[i + 1].strip('"') for i, t in enumerate(tokens) if t == "-device"]
    assert devices, "the array names no device at all; the parse lost the array"
    for spec in devices:
        assert spec.split(",")[0].lower() not in DISPLAY_MODELS, "%s is a display device" % spec
    assert sum("x-vga=on" in spec for spec in devices) == 1, \
        "the card, and only the card, is to own legacy VGA"


def test_the_launcher_arms_the_capture_before_it_starts_the_guest():
    """The feed has to be live when the card's firmware first writes to the panel.

    Both boots of 2026-12-08 were first photographed about 40 s after the guest started, with the
    miniport's file already open, because the capture began once QEMU was up and its login and settle
    take ten seconds. It is now started first, and the guest waits for the file it writes.
    """
    src = (ROOT / "run-experiment.sh").read_text()
    launch = src.index('"$RIG/feed-capture.py" "$RUN"')
    guest = src.index('"$RIG/start-boot-detached.sh" || {')
    assert launch < guest, "the capture was started after the guest, and missed its first seconds"
    assert src.index('for _ in $(seq 1 60); do') < guest, "the guest does not wait for the capture to arm"
    assert '--ready-file "$RUN/feed/ready"' in src
    assert 'amend "frames=attempted" "feed_started=$(cat "$RUN/feed/ready")"' in src, \
        "the record carries the time the capture armed, which is what --audit compares"


def test_a_refused_launch_stops_the_capture_the_launcher_started():
    src = (ROOT / "run-experiment.sh").read_text()
    refusal = src.index('"$RIG/start-boot-detached.sh" || {')
    block = src[refusal:src.index("exit 2; }", refusal)]
    assert 'kill "$FEED_PID"' in block and 'kill "$FEED_BROWSER"' in block, \
        "a browser left holding the DevTools port collides with the next run"


def test_the_launcher_reads_the_registers_while_the_guest_holds():
    """The pair's first boot ran six hundred seconds and left one register read, taken by hand afterwards.

    `read-hw-state.py` existed and read only through a live guest's monitor, and nothing in the loop
    called it. The sampler now starts once the guest has, on the hold's own schedule, and the record
    says whether it ran.
    """
    src = (ROOT / "run-experiment.sh").read_text()
    started = src.index('amend "started=$(date -u +%Y-%m-%dT%H:%M:%SZ)" "outcome=booting"')
    hold = src.index('"$RIG/read-hw-state.py" --monitor "$RIG/mon.sock" --out "$RUN/hw-state/hold.txt"')
    assert started < hold < src.index('printf \'hold: %ss before the run is closed\\n\''), \
        "the hold's read has to start with the guest and before the hold is counted"
    assert '--hold "$HOLD"' in src, "the schedule is the hold's, not a number of this script's own"
    assert 'amend "hw_state=attempted" "hw_state_file=hw-state/hold.txt"' in src
    assert 'amend "hw_state=unattempted" "hw_state_reason=the monitor socket never appeared"' in src, \
        "a hold with no read has to say so in the record rather than leave a reader to notice an absent file"
    assert src.index('for _ in $(seq 1 40); do [ -S "$RIG/mon.sock" ] && break; sleep 0.25; done') < hold, \
        "the sampler connects once the socket exists; before that there is nothing to connect to"


def test_the_monitor_is_free_when_the_launcher_asks_for_the_shutdown():
    """The monitor takes one connection. A sampler still holding it would turn a measured shutdown into a timeout."""
    src = (ROOT / "run-experiment.sh").read_text()
    hold = src.index('--out "$RUN/hw-state/hold.txt"')
    stopped = src.index('if [ -n "$HW_PID" ]; then kill "$HW_PID" 2>/dev/null || true; wait "$HW_PID"')
    close = src.index('"$RIG/monq.py" system_powerdown')
    after = src.index('--out "$RUN/hw-state/close.txt"')
    waited = src.index('"$RIG/guest-running.sh" wait "$TIMEOUT"')
    assert hold < stopped < close < after < waited, \
        "the order is: the hold's read, its stop, the shutdown request, the shutdown's read, the wait"
    assert '--samples 6 --interval 4' in src[after:waited], \
        "six samples four seconds apart reach the logoff picture, which came eight seconds after the request"
    assert 'amend "hw_state_${part}_samples=$n"' in src, "the record says how many samples each read left"


def test_every_option_has_a_default_so_a_boot_without_it_does_not_die_on_an_unbound_name():
    """The first boot launched without `--overlay-edit` died on `OVERLAY_EDIT: unbound variable`.

    The launcher runs under `set -u`, the option's wiring gave the variable a value only when the flag
    was passed, and every boot since the wiring landed passed the flag. call/0046 retired the edit, and
    the pair's first boot was the first without it.
    """
    import re
    src = (ROOT / "run-experiment.sh").read_text()
    declared = set(re.findall(r"--([a-z-]+\))\s+([A-Z_]+)=", src))
    defaults = src[src.index("GOLDEN=\"\""):src.index("while [ $# -gt 0 ]")]
    named = set(re.findall(r"([A-Z_]+)=", defaults))
    missing = sorted(var for flag, var in declared if var not in named)
    assert not missing, "set by an option and given no default: %s" % ", ".join(missing)


@pytest.mark.parametrize("script", sorted(p.name for p in ROOT.glob("*.sh")))
def test_every_script_parses_as_shell(script):
    """The tests above read the launcher as text, and text cannot show a quote that closed early.

    On 2026-12-09 a `printf` carrying an apostrophe written as a backslash and a quote, inside
    single quotes, broke the launcher while every test that reads it passed. `bash -n` starts
    nothing and runs nothing: it refuses a file it cannot read, and that is the whole of it.
    """
    got = subprocess.run(["bash", "-n", str(ROOT / script)], capture_output=True, text=True)
    assert got.returncode == 0, "%s does not parse: %s" % (script, got.stderr.strip())

