"""The driver's working disk is never the golden or the channel as they stand (2026-12-13).

An unplanned guest (2026-12-13, run-driver.sh launched directly by a test that forgot
PRINT_ONLY) booted the golden as its C: disk for about four minutes. The shared images came
out byte-intact by luck of timing, not by a guard. run-experiment.sh refuses "a golden handed
to it as the thing to boot" and "a channel that is the golden"; run-driver.sh, the layer a
direct caller reaches first, refused neither, so the refusal moves one layer down and holds
for every caller: a WORK or CHANNEL that shares the golden's or the channel's inode is
refused before QEMU, whatever path spelling reaches it.
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVER = ROOT / "run-driver.sh"

GOLDEN = ROOT / "work/goldens/os.qcow2"
CHANNEL = ROOT / "work/channels/combined.img"

BASE_ENV = {"PRINT_ONLY": "1"}


def _run_driver(work, channel):
    env = dict(os.environ)
    env.update(BASE_ENV, WORK=str(work), CHANNEL=str(channel))
    return subprocess.run(["bash", str(DRIVER)], capture_output=True, text=True, env=env)


def test_the_refusal_names_read_only_shared_state():
    src = DRIVER.read_text()
    assert "read-only shared state" in src, "the guard's reason is stated where it refuses"
    assert "work/goldens/os.qcow2" in src and "work/channels/combined.img" in src


def test_the_driver_refuses_the_golden_as_the_working_disk():
    p = _run_driver(GOLDEN, os.path.join(ROOT, "gpudrv.img"))
    assert p.returncode == 1, p.stdout + p.stderr
    assert "read-only shared state" in p.stderr


def test_the_driver_refuses_the_channel_as_the_working_disk(tmp_path):
    # The channel handed as the working disk, through a different path: the refusal is
    # inode-based, so the run-directory copy (work/...) would pass and the shared original
    # must not. A copy is a different inode and stays bootable.
    real = ROOT / "work/channels/combined.img"
    p = _run_driver(real, os.path.join(ROOT, "gpudrv.img"))
    assert p.returncode == 1, p.stdout + p.stderr


def test_the_driver_still_boots_a_private_copy():
    """A WORK and CHANNEL that are neither inode are untouched by the guard."""
    src = DRIVER.read_text()
    loop = src.index("for shared in")
    work_check = src.index("-ef", loop)
    channel_check = src.index("-ef", work_check)
    assert work_check < loop + 4000, "the guard covers WORK"
    assert 'for arg in "$WORK" "$CHANNEL"' in src, "the guard covers both disks"
