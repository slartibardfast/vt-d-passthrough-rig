"""The launcher's boot command keeps its environment prefix, and the witness stands outside it.

On 2026-12-11 an inserted pre-boot sample landed inside the `VAR=...` prefix of the
`start-boot-detached.sh` call, so `WORK`, `CHANNEL` and the sockets never reached the launcher and
the guest booted on the default channel. This test reads the script as text, because the fault is
structural and a boot is the only other way to see it.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "run-experiment.sh"


def _boot_prefix(lines):
    """The index of the `KD_SOCK=` line that opens the boot command's environment prefix,
    and the index of the line that closes it with the launcher call."""
    boot = next(i for i, l in enumerate(lines)
                if '"$RIG/start-boot-detached.sh"' in l and not l.lstrip().startswith("#"))
    prefix = max(i for i in range(boot) if lines[i].startswith('KD_SOCK="$KD_SOCK"'))
    return prefix, boot


def test_the_boot_keeps_its_environment_prefix():
    lines = SOURCE.read_text().splitlines()
    prefix, boot = _boot_prefix(lines)
    assert prefix < boot, "the prefix must precede the command it belongs to"
    for line in lines[prefix:boot]:
        assert line.rstrip().endswith("\\"), "a line inside the prefix must continue it: %r" % line


def test_the_pre_boot_witness_stands_outside_the_prefix():
    lines = SOURCE.read_text().splitlines()
    prefix, _ = _boot_prefix(lines)
    witness = next(i for i, l in enumerate(lines)
                   if "intx_state before" in l and not l.lstrip().startswith("#"))
    assert witness < prefix, "the pre-boot sample must run as its own command, before the prefix"


def test_the_launcher_refuses_a_start_outside_the_window():
    src = SOURCE.read_text()
    assert "the hardware window is closed (06:15 to 12:00 UTC)" in src
    assert 'NOW=${WINDOW_NOW:-$(date -u +%H%M)}' in src
    assert '[ "$NOW" -lt 1200 ] && [ "$NOW" -ge 615 ]' in src


def test_a_closed_window_refuses_before_any_boot(tmp_path):
    import os, subprocess
    env = dict(os.environ)
    env["WINDOW_NOW"] = "1030"
    p = subprocess.run([str(SOURCE), "--golden", "x", "--channel", "y", "--name", "z"],
                       capture_output=True, text=True, env=env)
    assert p.returncode == 2, p.stdout + p.stderr
    assert "the hardware window is closed" in p.stderr


def test_the_relay_follows_the_run_socket():
    src = (ROOT / "ptyrelay.py").read_text()
    assert 'os.environ.get("KD_SOCK"' in src, "the relay must read the per-run KD socket"
    assert 'os.environ.get("KD_LINK"' in src
