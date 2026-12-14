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


def make(d, fw=True, flags=1, sram=b"", census="", event=None):
    d.mkdir(exist_ok=True)
    payload = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC] if sram == "ucode" else sram
    (d / "smc-sram.bin").write_bytes(payload)
    w = {"fw": fw, "flags": flags}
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
