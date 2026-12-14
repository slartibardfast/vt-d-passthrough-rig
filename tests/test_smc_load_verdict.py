"""The SMC-load judge (plan/0012#the-smc-load-judge): Q1's bar on a run's witnesses."""
import json
import os
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
JUDGE = os.path.join(RIG, "smc-load-verdict.py")
UCODE = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")


def run(d):
    return subprocess.run([sys.executable, JUDGE, str(d)], capture_output=True, text=True)


def make(d, fw=True, flags=1, sram=b"", census="", event=None, stage="upload-return"):
    d.mkdir(exist_ok=True)
    payload = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC] if sram == "ucode" else sram
    (d / "smc-sram.bin").write_bytes(payload)
    w = {"fw": fw, "flags": flags}
    if stage is not None:
        w["stage"] = stage
    if event is not None:
        w["debug_arm"] = True
        w["event_signaled"] = event
    json.dump(w, (d / "smc-witness.json").open("w"))
    (d / "asserts.txt").write_text(census)
    return d


def test_pass(tmp_path):
    r = run(make(tmp_path / "r", sram="ucode"))
    assert r.returncode == 0, r.stdout
    assert "LOADED" in r.stdout


def test_no_sram_witness(tmp_path):
    d = tmp_path / "r"
    make(d, sram="ucode")
    (d / "smc-sram.bin").unlink()
    r = run(d)
    assert r.returncode == 1
    assert "no smc-sram.bin" in r.stdout


def test_wrong_hash(tmp_path):
    r = run(make(tmp_path / "r", sram=b"\0" * 0x1FDEC))
    assert r.returncode == 1
    assert "not the ucode" in r.stdout


def test_not_from_firmware(tmp_path):
    r = run(make(tmp_path / "r", fw=False, sram="ucode"))
    assert r.returncode == 1
    assert "not running from firmware" in r.stdout


def test_interrupts_disabled(tmp_path):
    r = run(make(tmp_path / "r", flags=0, sram="ucode"))
    assert r.returncode == 1
    assert "interrupts-enabled bit is not set" in r.stdout


def test_smc_failure_assert_census(tmp_path):
    r = run(make(tmp_path / "r", sram="ucode", census="cislands_hwmgr.c[2660] No proper smc firmware"))
    assert r.returncode == 1
    assert "2660" in r.stdout


def test_debug_arm_event(tmp_path):
    r = run(make(tmp_path / "r", sram="ucode", event=False))
    assert r.returncode == 1
    assert "event is not signaled" in r.stdout


def test_input_error(tmp_path):
    r = subprocess.run([sys.executable, JUDGE, str(tmp_path / "absent")],
                       capture_output=True, text=True)
    assert r.returncode == 2


@pytest.mark.parametrize("run_name", [
    "combined", "descriptor", "dispatch", "smc", "channel-combined-20261207T143217Z",
])
def test_existing_runs_grade_no(run_name):
    """Every existing boot is a No: none carries the SMC witnesses. The judge
    names the missing witness rather than guessing from absence."""
    d = os.path.join(RIG, "work", "runs", run_name)
    if not os.path.isdir(d):
        pytest.skip("run directory not on this machine")
    r = run(d)
    assert r.returncode == 1, r.stdout
    assert "not witnessed" in r.stdout or "no smc-witness" in r.stdout


def test_a_post_run_read_does_not_establish_the_load(tmp_path):
    """The load is proven only between the upload and the firmware's first writes.

    A read taken after the guest ended can hash exactly like the ucode and still
    prove nothing: the firmware may have written and the read may be of a later
    image. Measured 2026-12-14: the three completed boots each carried a post-run
    read, and the assistant graded them LOADED on a criterion it invented after
    the fact. The judge now refuses a witness whose stage is not the uploader's
    return, and names the rule it applies."""
    r = run(make(tmp_path / "r", sram="ucode", stage=None))
    assert r.returncode == 1, r.stdout
    assert "not taken at the uploader's return" in r.stdout


def test_a_running_firmware_with_a_partial_run_does_not_pass(tmp_path):
    """The shape all three 2026-12-14 boots actually had: the state says running,
    the image matches for 21 bytes and then diverges. A run of equal bytes is not
    the ucode; the judge must not accept it."""
    uc = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC]
    mutated = bytearray(uc)
    mutated[0x15] ^= 0x01
    r = run(make(tmp_path / "r", sram=bytes(mutated), stage="post-run"))
    assert r.returncode == 1, r.stdout
    assert "not taken at the uploader's return" in r.stdout
    assert "not the ucode" in r.stdout


def test_a_load_time_witness_that_differs_by_one_byte_is_not_the_load(tmp_path):
    """At the loader's return the whole payload is the ucode or the load did not
    happen; one differing byte is a No, not a tolerance."""
    uc = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC]
    mutated = bytearray(uc)
    mutated[0x100] ^= 0xFF
    r = run(make(tmp_path / "r", sram=bytes(mutated)))
    assert r.returncode == 1
    assert "not the ucode" in r.stdout


@pytest.mark.parametrize("run_name", [
    "q1-smc-load-3-20261214T160209Z",
    "q1-smc-load-4-20261214T161346Z",
    "q1-smc-load-5-20261214T162650Z",
])
def test_the_three_completed_boots_do_not_establish_the_load(run_name):
    """The re-grade, held as a test: the three boots of 2026-12-14 are observations
    (the guest completed with the SMC running), not proof of the load. Their
    witness is a post-run read, so the judge refuses them and says why."""
    d = os.path.join(RIG, "work", "runs", run_name)
    if not os.path.isdir(d):
        pytest.skip("the boot's evidence is not on this machine")
    r = run(d)
    assert r.returncode == 1, r.stdout
    assert "not taken at the uploader's return" in r.stdout
