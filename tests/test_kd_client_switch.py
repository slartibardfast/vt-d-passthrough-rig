"""The debug arm's launch path (plan/0012's launch-path task, work of 2026-12-13).

Five checks, each visible in the scripts as text because the boot is the only other way to
see them: the collector switch, the collector refusal that stays unconditioned, the relay
helper the launcher drives, the symbol path kdrun.sh carries, and the timeout path's break
dispatch to whichever client the run uses.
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
    block = src[start:end]
    assert "kdc.py" in block, "the collector start belongs inside the guard"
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
    assert 'dosdevices/com1' in src, "the helper repoints Wine's com1 at the relay's link"
    assert 'ln -sfn' in src, "the mapping is a symlink, as the harness records"
    assert "kdc-running.sh" in src, "the helper refuses a collector for the same reason"
    assert "ptyrelay.py" in src, "the helper is the relay's launcher"
    assert "ptyrelay" in src and "refus" in src, "a stale relay is refused before the boot"
    assert "mkfifo" in src and "KDIN" in src, "the command FIFO is created fresh"


def test_kdrun_carries_a_symbol_path(tmp_path):
    src = KDRUN.read_text()
    assert "https://msdl.microsoft.com/download/symbols" in src, "the public server is named"
    assert "-y" in src, "kd.exe takes the symbol path"
    assert "srv*" in src, "the path is the srv* chain"
    assert "symcache" in src, "the local cache sits under the prefix"
    assert "mkdir" in src, "the cache is created before wine runs"


def test_the_timeout_path_sends_the_break_through_the_link_when_the_switch_is_set():
    src = EXPERIMENT.read_text()
    branch = 'if [ "${KD_CLIENT:-}" = none ]; then'
    assert branch in src, "the timeout dispatch names the switch"
    start = src.index(branch)
    else_at = src.index("else", start)
    ctx = src.index("printf 'ctx\\n'", start)
    assert abs(start) < 10 ** 9 and start < else_at < ctx, \
        "the kdc commands sit in the else branch"
    bytes_line = next(l for l in src[start:].splitlines() if "\\162\\162\\162\\162" in l)
    assert "KD_LINK" in bytes_line, "the break rides the relay's link"