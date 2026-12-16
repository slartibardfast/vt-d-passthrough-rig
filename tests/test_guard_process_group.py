"""The guard loop dies with its boot (plan/0013#the-guard-dies-with-its-boot).

`attribution-ladder.sh` starts `guard_loop` as a backgrounded subshell and, at boot end, signals
only that subshell: the `sudo -n python3 sensor-guard.py` child keeps running and keeps appending
to the guard log. That is the mechanism behind rows 15 and 48, an armed line about 45 s after the
guest ended (call/0056). This test stands in a fake guard and a fake boot, drives the ladder end
to end, and asserts that no member of the guard's process group outlives the boot and that the log
gains no line after the boot's exit time.

The fake rig: the ladder is copied into a staged tree so its RIG resolves there; the staged
`run-experiment.sh` is a fake boot (sleeps, prints its exit time, exits 0) and the staged
`sensor-guard.py` is a fake guard (prints an armed line, then heartbeats until killed, with a
hard beat cap so a broken build cannot leave a runaway writer). A PATH stub answers
`date -u +%H` inside the window. PRINT_ONLY=1 rides the environment the whole way, so a staged
path that ever reached the real launcher could not boot.

The guard runs under `sudo -n`, so the fake guard's process is root-owned and a non-root signal
cannot reach it: the test proves the signal reaches that root child (the pid read from the log is
alive mid-run and gone after the ladder returns). ce-run.sh is checked to start no guard loop of
the same shape.
"""
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
LADDER = RIG / "attribution-ladder.sh"
CE_RUN = RIG / "ce-run.sh"

LINE = re.compile(r"(?:armed|beat): fake guard pid=(\d+) pgid=(\d+) t=([0-9.]+)")
BOOT_END = re.compile(r"boot-end t=([0-9.]+)")

FAKE_BOOT = """\
#!/usr/bin/env bash
# A fake boot for the guard-lifecycle test: it never launches anything; it sleeps, prints its
# exit time, and exits 0. PRINT_ONLY=1 rides the environment in case this path ever changes.
echo "boot-start pid=$$"
sleep "${FAKE_BOOT_SECONDS:-6}"
echo "boot-end t=$(date +%s.%N)"
exit 0
"""

FAKE_GUARD = """\
#!/usr/bin/env python3
# A fake guard: an armed line, then a heartbeat every second until killed, capped at 600 beats so
# a broken build cannot leave a runaway writer. Output lands in the guard log through the ladder's
# own `>> "$guard_log"` append, exactly as the real guard's does.
import os
import time

pid = os.getpid()
pgid = os.getpgid(0)
print("armed: fake guard pid=%d pgid=%d t=%.3f" % (pid, pgid, time.time()), flush=True)
for _ in range(600):
    time.sleep(1)
    print("beat: fake guard pid=%d pgid=%d t=%.3f" % (pid, pgid, time.time()), flush=True)
"""

FAKE_DATE = """\
#!/usr/bin/env bash
# Answers the ladder's window probe with an inside-window hour; every other use passes through.
if [ "$1" = "-u" ] && [ "$2" = "+%H" ]; then echo 13; exit 0; fi
exec /usr/bin/date "$@"
"""


def pid_state(pid):
    """'gone' (ESRCH), 'alive-root' (EPERM: exists, not ours to signal), or 'alive'."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "gone"
    except PermissionError:
        return "alive-root"
    return "alive"


def stage(tmp_path):
    """A staged rig tree: the ladder copy plus the fake boot, guard and date stub."""
    rig = tmp_path / "rig"
    rig.mkdir()
    for name, text in (("run-experiment.sh", FAKE_BOOT),
                       ("sensor-guard.py", FAKE_GUARD)):
        p = rig / name
        p.write_text(text)
        p.chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    d = bin_ / "date"
    d.write_text(FAKE_DATE)
    d.chmod(0o755)
    (tmp_path / "evidence").mkdir()
    (tmp_path / "runs").mkdir()
    (tmp_path / "channels").mkdir()
    order = tmp_path / "order.tsv"
    order.write_text("row\tarm\tin_arm\n1\tbare\t0\n")
    return rig, bin_, order


def parse_guard_log(log):
    out = []
    for line in log.read_text().splitlines():
        m = LINE.search(line)
        if m:
            out.append((int(m.group(1)), int(m.group(2)), float(m.group(3))))
    return out


def kill_fake_guards(log):
    """Mop up any fake guard the ladder left behind, so a broken build leaves no writer."""
    if not log.exists():
        return
    for pid, pgid, _ in parse_guard_log(log):
        subprocess.run(["sudo", "-n", "kill", "-KILL", "--", "-%d" % pgid],
                       capture_output=True)
        subprocess.run(["sudo", "-n", "kill", "-KILL", str(pid)], capture_output=True)


def test_guard_process_group_dies_with_its_boot(tmp_path):
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        pytest.skip("passwordless sudo is not available to this user; the guard cannot be "
                    "exercised as the ladder runs it")
    rig, bin_, order = stage(tmp_path)
    (rig / "attribution-ladder.sh").write_text(LADDER.read_text())
    (rig / "attribution-ladder.sh").chmod(0o755)
    evidence = tmp_path / "evidence"
    log = evidence / "row-1.guard.log"
    boot_log = evidence / "row-1.log"
    env = dict(os.environ,
               PATH="%s:%s" % (bin_, os.environ["PATH"]),
               ATTR_ORDER=str(order),
               ATTR_RUNS=str(tmp_path / "runs"),
               ATTR_EVIDENCE=str(evidence),
               ATTR_CHANNELS=str(tmp_path / "channels"),
               ATTR_GOLDEN=str(tmp_path / "golden.qcow2"),
               ATTR_PYTHON=str(RIG / "venv" / "bin" / "python"),
               FAKE_BOOT_SECONDS="6",
               PRINT_ONLY="1")

    proc = subprocess.Popen(["bash", str(rig / "attribution-ladder.sh"), "1"],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        # The fake guard must actually run, as a root process, before the boot ends: otherwise
        # the "gone" assertions below would be vacuous.
        deadline = time.time() + 10
        seen = []
        while time.time() < deadline and not seen:
            if log.exists():
                seen = parse_guard_log(log)
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        assert seen, ("the fake guard never printed through sudo -n while the boot ran; "
                      "stdout/stderr follow")
        pid, pgid, _ = seen[0]
        assert pid_state(pid) in ("alive-root", "alive"), \
            "the fake guard exited before the boot ended; the fixture is wrong"
        out, err = proc.communicate(timeout=90)
    except Exception:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
        kill_fake_guards(log)
        raise

    # All evidence is gathered before any mop-up: killing a surviving guard first would erase
    # exactly the defect this test exists to catch.
    entries = parse_guard_log(log)
    pids = {pid for pid, _, _ in entries}
    pgids = {pgid for _, pgid, _ in entries}
    states = {pid: pid_state(pid) for pid in pids}
    last_t = max((t for _, _, t in entries), default=0.0)
    boot_ends = [float(m.group(1))
                 for m in (BOOT_END.search(l) for l in boot_log.read_text().splitlines()) if m]
    lines_before = len(log.read_text().splitlines())
    time.sleep(3)
    lines_after = len(log.read_text().splitlines())
    kill_fake_guards(log)

    assert proc.returncode == 0, "the ladder failed: %s %s" % (out, err)
    assert "row 1 done (launcher exit 0)" in out, "the ladder did not reach its done line: %s" % out
    assert len(entries) >= 2, "the guard log lacks the armed line plus a heartbeat"

    # The guard loop must have run in its own process group, never the caller's: this is the
    # structural fact the boot-end group signal depends on.
    assert pgids != {os.getpgrp()}, \
        "the guard loop ran in the caller's process group; a group signal would hit the ladder"

    assert boot_ends, "the fake boot never printed its exit time"

    # Every guard process the log names is gone, root-owned ones included.
    for pid in pids:
        assert states[pid] == "gone", \
            "guard pid %d outlived the boot (state %r)" % (pid, states[pid])

    # The log gains no line after the boot's exit time, beyond the kill window's grace.
    assert last_t <= max(boot_ends) + 3.0, \
        "a guard line landed %.1f s after the boot exited" % (last_t - max(boot_ends))

    assert lines_after == lines_before, \
        "the guard log kept growing after the ladder returned (%d -> %d lines)" \
        % (lines_before, lines_after)


def test_ce_run_starts_no_guard_loop():
    """ce-run.sh starts no guard the same way (plan/0013: 'apply the same to ce-run.sh if it
    starts a guard the same way'). It does not, so the fix is the ladder's alone; this tripwire
    fails if a guard loop of that shape ever appears there."""
    text = CE_RUN.read_text().lower()
    assert "guard" not in text, \
        "ce-run.sh now mentions a guard; re-check plan/0013#the-guard-dies-with-its-boot for it"
