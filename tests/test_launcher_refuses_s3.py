"""The launchers refuse guest S3 (plan/0013#the-s3-safety-analysis).

The XP launchers carry the ACPI controller's S3-disable global as the machine type requires:
PIIX4_PM on the i440fx 'pc' machine (run-driver.sh) and ICH9-LPC on q35 (the reference launcher's
--q35 shape), and refuse an environment that would re-enable guest S3 (ALLOW_GUEST_S3) until a
protocol call permits it (S3-RESET-READING.md: a guest S3 entry and wake runs the VFIO device's
reset path). Every check here is a dry run - PRINT_ONLY=1 for run-driver.sh, --dry-run for the
reference launcher - so no guest is launched.
"""
import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "run-driver.sh"
EXPERIMENT = ROOT / "run-experiment.sh"
REFERENCE = ROOT / "run-linux-reference.sh"

ASSETS = (Path("/boot/vmlinuz-linux-zen"), ROOT / "work/linux-reference/initramfs-radeon.img",
          ROOT / "290x-vbios.rom", ROOT / "work/linux-reference/hawaii_smc.bin")


def run_driver(tmp_path, extra_env=None):
    work = tmp_path / "work.raw"
    work.write_bytes(b"stand-in")
    chan = tmp_path / "channel.img"
    chan.write_bytes(b"stand-in")
    env = dict(os.environ)
    env.pop("ALLOW_GUEST_S3", None)
    env.update({"PRINT_ONLY": "1", "WORK": str(work), "CHANNEL": str(chan)})
    if extra_env:
        env.update(extra_env)
    return subprocess.run(["bash", str(DRIVER)], capture_output=True, text=True, env=env)


def argv_of(proc):
    lines = [l for l in proc.stdout.splitlines() if l.startswith("qemu-argv: ")]
    assert lines, proc.stdout + proc.stderr
    return shlex.split(lines[0][len("qemu-argv: "):])


def globals_of(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-global"]


def test_run_driver_disables_s3_on_every_machine_type_it_uses(tmp_path):
    # the driver uses the pc (i440fx) machine for both accelerators; its ACPI controller is PIIX4_PM
    for accel in ("kvm", "tcg"):
        r = run_driver(tmp_path, {"ACCEL": accel})
        assert r.returncode == 0, r.stderr
        argv = argv_of(r)
        assert "-global" in argv, argv
        assert "PIIX4_PM.disable_s3=1" in globals_of(argv), (accel, globals_of(argv))
        assert not any(g.startswith("ICH9-LPC.") for g in globals_of(argv))


def test_run_driver_refuses_an_environment_that_would_re_enable_s3(tmp_path):
    r = run_driver(tmp_path, {"ALLOW_GUEST_S3": "1"})
    assert r.returncode != 0
    assert "ALLOW_GUEST_S3" in r.stderr and "S3" in r.stderr, r.stderr
    assert "qemu-argv:" not in r.stdout, "the refusal must come before the QEMU plan"


def test_run_experiment_refuses_allow_guest_s3():
    env = dict(os.environ)
    env["ALLOW_GUEST_S3"] = "1"
    r = subprocess.run(["bash", str(EXPERIMENT)], capture_output=True, text=True, env=env)
    assert r.returncode != 0
    assert "ALLOW_GUEST_S3" in r.stderr and "S3" in r.stderr, r.stderr


if not all(p.exists() for p in ASSETS):
    pytest.skip("the reference launcher's assets exist on the build host only",
                allow_module_level=True)


def reference_argv(*flags, extra_env=None):
    env = dict(os.environ)
    env.pop("ALLOW_GUEST_S3", None)
    if extra_env:
        env.update(extra_env)
    r = subprocess.run(["/bin/bash", str(REFERENCE), "--dry-run", *flags],
                       capture_output=True, text=True, cwd=str(ROOT), env=env)
    return r


def test_the_machine_type_selects_the_acpi_controller_global():
    r = reference_argv()
    assert r.returncode == 0, r.stdout + r.stderr
    pc = argv_of(r)
    assert "PIIX4_PM.disable_s3=1" in globals_of(pc), globals_of(pc)
    r = reference_argv("--q35")
    assert r.returncode == 0, r.stdout + r.stderr
    q35 = argv_of(r)
    assert "ICH9-LPC.disable_s3=1" in globals_of(q35), globals_of(q35)
    assert "PIIX4_PM.disable_s3=1" not in globals_of(q35)
    r = reference_argv(extra_env={"ALLOW_GUEST_S3": "1"})
    assert r.returncode != 0
    assert "ALLOW_GUEST_S3" in r.stderr and "S3" in r.stderr, r.stderr
