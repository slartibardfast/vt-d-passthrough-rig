"""The debug arm's launch path (plan/0012's launch-path task, work of 2026-12-13).

The checks are visible in the scripts as text, because the boot is the only other way to see
them: the collector switch, the collector refusal that stays unconditioned, the relay helper
with its detached Wine-side host, the symbol path kdrun.sh carries, the launcher's kd-host
hookup on the run's per-nonce socket, and the timeout path's break dispatch to whichever
client the run uses.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOT = ROOT / "start-boot-detached.sh"
KDRUN = ROOT / "kdrun.sh"
RELAY = ROOT / "start-kd-host.sh"
EXPERIMENT = ROOT / "run-experiment.sh"


def test_the_boot_starts_the_collector_only_without_the_switch():
    """KD_CLIENT=none keeps kdc.py off the run's KD socket; the default starts it."""
    src = BOOT.read_text()
    guard = 'if [ "${KD_CLIENT:-kdc}" != none ]; then'
    assert guard in src, "the collector switch is missing"
    start = src.index(guard)
    end = src.index("fi", start)
    assert "kdc.py" in src[start:end], "the collector start belongs inside the guard"
    assert 'printf \'KD_CLIENT=none' in src, "the run says when it leaves the socket free"


def test_the_boot_refuses_a_running_collector_whichever_client_it_serves():
    """An existing collector races this boot for the socket, with or without the switch."""
    src = BOOT.read_text()
    refusal = "a kdc.py collector is already running"
    switch = 'if [ "${KD_CLIENT:-kdc}" != none ]; then'
    assert src.index(refusal) < src.index(switch), "the refusal precedes the switch"
    for line in [l for l in src.splitlines() if "kdc-running.sh" in l]:
        assert "KD_CLIENT" not in line, "the refusal stays unconditioned"


def test_the_relay_helper_names_the_run_socket_and_repoints_com1(tmp_path):
    src = RELAY.read_text()
    assert 'SOCK=${KD_SOCK:-/tmp/opencode/kd.sock}' in src, "the relay reads the run's socket"
    assert 'LINK=${KD_LINK:-/tmp/com1}' in src, "the link keeps its default"
    assert 'dosdevices/com1' in src and 'ln -sfn' in src, \
        "the helper repoints Wine's com1 at the relay's link"
    assert "kdc-running.sh" in src, "the helper refuses a collector for the same reason"
    assert "ptyrelay.py" in src, "the helper is the relay's launcher"
    assert "pgrep" in src and "$RIG/ptyrelay.py" in src, \
        "a stale relay is refused before the boot (a changed pts breaks kd.exe mid-boot)"
    assert "mkfifo" in src and "KDIN" in src, "the command FIFO is created fresh"


def test_the_relay_helper_starts_the_host_detached():
    """kd.exe owns the socket from before the guest; its INIT waits in the pty until then."""
    src = RELAY.read_text()
    assert "kdrun.sh" in src, "the helper starts the Wine-side host"
    assert "nohup" in src, "the host runs detached, outside the caller's group"
    assert "KDOUT" in src, "the kd log is the host's own artifact"
    assert "KDIN" in src, "the host reads its commands through the fresh FIFO"
    assert "KD_B" in src, "the break-on-connect rides to the host"


def test_kdrun_can_take_an_initial_command_string():
    """The kd command set's commands ride kd.exe's -c; the measured shape of the proof boot."""
    src = KDRUN.read_text()
    assert "KD_C" in src and "-c \"$KD_C\"" in src, "the command string rides kd.exe's -c"


def test_kdrun_carries_a_symbol_path():
    src = KDRUN.read_text()
    assert "https://msdl.microsoft.com/download/symbols" in src, "the public server is named"
    assert "-y" in src, "kd.exe takes the symbol path"
    assert "srv*" in src, "the path is the srv* chain"
    assert "symcache" in src, "the local cache sits under the prefix"
    assert "mkdir" in src, "the cache is created before wine runs"


def test_kdrun_opens_the_fifo_nonblocking():
    """A reader open blocks forever without a writer, and a first writer open the same way;
    O_RDWR opens at once and keeps the FIFO writable for the operator's whole session."""
    src = KDRUN.read_text()
    assert 'exec 3<> "$KDIN"' in src, "the FIFO is opened read-write, non-blocking"


def test_kdrun_can_break_in_on_connect():
    """KD_B=1 adds the debugger's own -b, which breaks the target during kd.exe's initial
    communication — the debugger-side break that kd-none's first boots lacked."""
    src = KDRUN.read_text()
    assert '"$KD_B"' in src or "${KD_B:-}" in src, "the break-on-connect is env-gated"
    assert '"-b"' in src, "the flag is kd.exe's plain -b"


def test_the_launcher_starts_the_kd_host_on_the_run_socket():
    """With the switch set, the launcher starts the relay and the host before the guest."""
    src = EXPERIMENT.read_text()
    idx = src.index('"$RIG/start-kd-host.sh"')
    guard = src.rindex('if [ "${KD_CLIENT:-}" = none ]; then', 0, idx)
    call = src[guard:src.index("fi", idx)]
    assert 'KD_SOCK="$KD_SOCK"' in call, "the helper takes the run's per-nonce socket"
    assert "$RUN" in call, "the relay's artifacts land in the run directory"
    assert "KDIN" in call, "the host's command FIFO is the run's"


def test_the_timeout_path_sends_the_break_through_the_link_when_the_switch_is_set():
    src = EXPERIMENT.read_text()
    marker = src.index("The debugger break-in, through whichever client the run uses")
    branch = src.index('if [ "${KD_CLIENT:-}" = none ]; then', marker)
    else_at = src.index("else", branch)
    end = src.index("fi", else_at)
    kd_branch = src[branch:else_at]
    assert "\\142\\142\\142\\142" in kd_branch, "the break is the four-hello packet"
    assert "KD_LINK_RUN" in kd_branch, "the break rides the relay's link"
    assert "printf 'break" not in kd_branch and "printf 'ctx" not in kd_branch, \
        "the kdc text commands stay in their own branch"
    kdc_branch = src[else_at:end]
    assert "hold-all" in kdc_branch and "printf 'break" in kdc_branch, \
        "the kdc branch keeps its measured shape"


def test_the_kd_host_is_stopped_at_the_runs_end():
    """A kd host outliving its run refuses the next launch (measured, kd-cycle-02); the
    launcher stops its own relay and kd where it closes the run."""
    src = EXPERIMENT.read_text()
    tail_start = src.rindex("if [ \"${KD_CLIENT:-}\" = none ]; then")
    tail = src[tail_start:]
    assert 'pkill -f "$RIG/kdrun.sh"' in tail, "the kd host is this run's"
    assert 'pkill -f "$RIG/ptyrelay.py"' in tail, "the relay's socket and COM1 pair are this run's"
    assert "rm -f /tmp/com1" in tail, "the leftover link goes with them"


def test_the_hang_capture_runs_inside_the_timeout_path():
    """kd-cycle-03's -c dance raced the launcher's kd cleanup; the capture belongs to the
    launcher's kd branch, between the break and the dump."""
    src = EXPERIMENT.read_text()
    marker = src.index("The debugger break-in, through whichever client the run uses")
    branch = src.index('if [ "${KD_CLIENT:-}" = none ]; then', marker)
    else_at = src.index("else", branch)
    kd_branch = src[branch:else_at]
    assert "kd-hang-capture.sh" in kd_branch, "the capture is the launcher's own act"
    break_at = kd_branch.index("printf")
    assert branch + break_at < src.index("dump-guest-memory", branch), \
        "the capture runs before the launch stops the guest"

    cap = (ROOT / "kd-hang-capture.sh").read_text()
    assert "kdrun.sh" in cap, "the capture relaunches the host"
    assert "q'" in cap or "; q" in cap, "the capture's script quits the debugger when done"
    assert "KDOUT" in cap, "the capture's output lands in the run directory"
    for cmd in ("!running -ti", "!stacks 2 ati2mtag", "!stacks 2 videoprt", "!dpcs", "!timer"):
        assert cmd in cap, "%s belongs in the command set" % cmd
