"""The benchmark disk: a third IDE drive, attached only when BENCH names it, whose writes are thrown away.

dc allowed it on 2026-12-30. Every launch here is PRINT_ONLY; nothing boots.
"""
import os
import subprocess
from pathlib import Path

DRIVER = Path(__file__).resolve().parent.parent / "run-driver.sh"


def plan(tmp_path, bench=None):
    for name in ("disk.raw", "channel.img"):
        (tmp_path / name).write_bytes(b"x")
    env = {k: v for k, v in os.environ.items() if k != "BENCH"}
    env.update(PRINT_ONLY="1", WORK=str(tmp_path / "disk.raw"), CHANNEL=str(tmp_path / "channel.img"))
    if bench is not None:
        env["BENCH"] = str(bench)
    return subprocess.run(["bash", str(DRIVER)], capture_output=True, text=True, env=env)


def test_an_ordinary_boot_has_no_third_drive(tmp_path):
    p = plan(tmp_path)
    assert p.returncode == 0, p.stderr
    assert "index=1" not in p.stdout


def test_the_named_disk_is_attached_and_its_writes_are_discarded(tmp_path):
    disk = tmp_path / "bench.img"
    disk.write_bytes(b"x")
    p = plan(tmp_path, disk)
    assert p.returncode == 0, p.stderr
    line = next(l for l in p.stdout.replace(" -", "\n-").splitlines() if "bench.img" in l)
    assert "if=ide" in line and "index=1" in line and "snapshot=on" in line


def test_a_missing_disk_is_refused(tmp_path):
    p = plan(tmp_path, tmp_path / "absent.img")
    assert p.returncode == 1
    assert "missing benchmark disk" in p.stderr
