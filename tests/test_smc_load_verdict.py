"""The SMC-load judge (plan/0012#the-smc-load-judge): Q1's bar on a run's witnesses."""
import json
import os
import struct
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
JUDGE = os.path.join(RIG, "smc-load-verdict.py")
UCODE = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")

UCODE_SHA256 = "a281f69e608fe0492458164380729655d86abd34280fe9d1cd35f07f7fb57236"


def run(d):
    return subprocess.run([sys.executable, JUDGE, str(d)], capture_output=True, text=True)


EVIDENCE = {
    "ruling": "dc 2026-12-14: the evidence chain, not an SRAM snapshot",
    "candidate_sha256": "dc8d2651475a" + "0" * 52,
    "descriptor": {"count": 1, "load": 0x20000, "size": 0x1FDEC, "source": 0x32C120},
    "emulation": {"ucode_sha256": "9eac7983d0a96d60a887b1da00874968e85191bdddea8d2da5dbae6e44990503",
                  "equal": True},
}


def ucode_bound(fn):
    """The test binds the card's own ucode; name the hash, skip when it is absent."""
    return pytest.mark.skipif(
        not os.path.exists(UCODE),
        reason="the real ucode work/linux-reference/hawaii_smc.bin (sha256 %s) is absent; "
               "real firmware is not committed" % UCODE_SHA256)(fn)


def as_read(payload):
    """The register read returns words; the raw file stores each little-endian."""
    n = len(payload) // 4
    return struct.pack("<%dI" % n, *struct.unpack(">%dI" % n, payload[:n * 4]))


def make(d, fw=True, flags=1, sram=b"", census="", event=None, evidence="ok"):
    d.mkdir(exist_ok=True)
    payload = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC] if sram == "ucode" else sram
    (d / "smc-after.bin").write_bytes(as_read(payload))
    w = {"fw": fw, "flags": flags}
    if event is not None:
        w["debug_arm"] = True
        w["event_signaled"] = event
    json.dump(w, (d / "smc-witness.json").open("w"))
    (d / "asserts.txt").write_text(census)
    if evidence == "ok":
        json.dump(EVIDENCE, (d / "smc-load-evidence.json").open("w"))
    elif evidence is not None:
        json.dump(evidence, (d / "smc-load-evidence.json").open("w"))
    return d


@ucode_bound
def test_pass(tmp_path):
    r = run(make(tmp_path / "r", sram="ucode"))
    assert r.returncode == 0, r.stdout
    assert "LOADED" in r.stdout


@ucode_bound
def test_not_from_firmware(tmp_path):
    r = run(make(tmp_path / "r", fw=False, sram="ucode"))
    assert r.returncode == 1
    assert "not running from firmware" in r.stdout


@ucode_bound
def test_interrupts_disabled(tmp_path):
    r = run(make(tmp_path / "r", flags=0, sram="ucode"))
    assert r.returncode == 1
    assert "interrupts-enabled bit is not set" in r.stdout


@ucode_bound
def test_smc_failure_assert_census(tmp_path):
    r = run(make(tmp_path / "r", sram="ucode", census="cislands_hwmgr.c[2660] No proper smc firmware"))
    assert r.returncode == 1
    assert "2660" in r.stdout


@ucode_bound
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


@ucode_bound
def test_a_run_without_the_evidence_chain_is_not_loaded(tmp_path):
    """dc's ruling (2026-12-14): the SRAM snapshot is unattainable, so the load is
    carried by the evidence chain. A run that does not carry it is a No, named."""
    r = run(make(tmp_path / "r", sram="ucode", evidence=None))
    assert r.returncode == 1, r.stdout
    assert "no smc-load-evidence.json" in r.stdout


@ucode_bound
def test_a_descriptor_that_does_not_name_the_ucode_is_not_loaded(tmp_path):
    ev = dict(EVIDENCE)
    ev["descriptor"] = dict(EVIDENCE["descriptor"], size=0x1000)
    r = run(make(tmp_path / "r", sram="ucode", evidence=ev))
    assert r.returncode == 1
    assert "descriptor" in r.stdout


@ucode_bound
def test_an_emulation_that_is_not_equal_is_not_loaded(tmp_path):
    ev = dict(EVIDENCE)
    ev["emulation"] = dict(EVIDENCE["emulation"], equal=False)
    r = run(make(tmp_path / "r", sram="ucode", evidence=ev))
    assert r.returncode == 1
    assert "emulation" in r.stdout


@pytest.mark.parametrize("run_name", [
    "q1-smc-load-3-20261214T160209Z",
    "q1-smc-load-4-20261214T161346Z",
    "q1-smc-load-5-20261214T162650Z",
])
def test_the_three_completed_boots_grade_loaded_on_the_evidence_chain(run_name):
    """dc's ruling, held as a test: the three completed boots of 2026-12-14 are Q1's
    evidence once each carries the chain (descriptor size/load, emulation equal,
    firmware running, flags, census). A missing chain is a skip here, never a pass."""
    d = os.path.join(RIG, "work", "runs", run_name)
    if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "smc-load-evidence.json")):
        pytest.skip("the boot's evidence chain is not recorded on this machine")
    r = run(d)
    assert r.returncode == 0, r.stdout


@ucode_bound
def test_an_sram_that_does_not_hold_the_image_is_not_loaded(tmp_path):
    r = run(make(tmp_path / "r", sram=bytes(0x1FDEC)))
    assert r.returncode == 1
    assert "SRAM does not hold the ucode" in r.stdout


@ucode_bound
def test_a_run_whose_sram_was_not_read_is_not_loaded(tmp_path):
    d = make(tmp_path / "r", sram="ucode")
    (d / "smc-after.bin").unlink()
    r = run(d)
    assert r.returncode == 1
    assert "no smc-after.bin" in r.stdout
