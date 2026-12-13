"""The driver's working disk is never the golden or the channel as they stand (2026-12-13).

An unplanned guest (2026-12-13, run-driver.sh launched directly by a test that forgot
PRINT_ONLY) booted the golden as its C: disk for about four minutes. The shared images came
out byte-intact by luck of timing, not by a guard. run-experiment.sh refuses "a golden handed
to it as the thing to boot" and "a channel that is the golden"; run-driver.sh, the layer a
direct caller reaches first, refused neither, so the refusal moves one layer down and holds
for every caller: a WORK or CHANNEL that shares the golden's or the channel's inode is
refused before QEMU, whatever path spelling reaches it.

The shared roots are gitignored and live only on hosts that materialized them, so the tests
materialize them when absent and remove exactly what they created (the local host keeps its
real multi-gigabyte images; the CI runner runs against one-byte stand-ins).
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVER = ROOT / "run-driver.sh"

GOLDEN = ROOT / "work/goldens/os.qcow2"
CHANNEL = ROOT / "work/channels/combined.img"


class _SharedStandIn:
    """Materialize a shared root if the host lacks it; remove only a created file."""

    def __init__(self, *paths):
        self._paths = paths
        self._created = []

    def __enter__(self):
        for p in self._paths:
            if not p.is_file():
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"read-only stand-in")
                self._created.append(p)
        return self

    def __exit__(self, *exc):
        for p in self._created:
            p.unlink()
        return False


def _run_driver(work, channel):
    env = dict(os.environ)
    env.update({"PRINT_ONLY": "1", "WORK": str(work), "CHANNEL": str(channel)})
    return subprocess.run(["bash", str(DRIVER)], capture_output=True, text=True, env=env)


def test_the_refusal_names_read_only_shared_state():
    src = DRIVER.read_text()
    assert "read-only shared state" in src, "the guard's reason is stated where it refuses"
    assert "work/goldens/os.qcow2" in src and "work/channels/combined.img" in src


def test_the_driver_refuses_the_golden_as_the_working_disk(tmp_path):
    chan = tmp_path / "channel.img"
    chan.write_bytes(b"")
    with _SharedStandIn(GOLDEN):
        p = _run_driver(GOLDEN, chan)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "read-only shared state" in p.stderr, p.stdout + p.stderr


def test_the_driver_refuses_the_channel_as_the_working_disk(tmp_path):
    disk = tmp_path / "disk.img"
    disk.write_bytes(b"")
    with _SharedStandIn(CHANNEL):
        p = _run_driver(CHANNEL, disk)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "read-only shared state" in p.stderr, p.stdout + p.stderr


def test_the_driver_refuses_either_disk_handed_either_way(tmp_path):
    """The guard covers WORK and CHANNEL symmetrically, so the golden refuses as the channel."""
    disk = tmp_path / "disk.img"
    disk.write_bytes(b"")
    with _SharedStandIn(GOLDEN):
        p = _run_driver(disk, GOLDEN)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "read-only shared state" in p.stderr, p.stdout + p.stderr


def test_the_driver_still_boots_a_private_copy(tmp_path):
    """A WORK and CHANNEL that are neither inode are untouched by the guard."""
    src = DRIVER.read_text()
    assert 'for arg in "$WORK" "$CHANNEL"' in src, "the guard covers both disks"
    disk = tmp_path / "disk.img"
    disk.write_bytes(b"")
    chan = tmp_path / "channel.img"
    chan.write_bytes(b"")
    p = _run_driver(disk, chan)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "read-only shared state" not in p.stderr
    assert "qemu-argv:" in p.stdout
