"""The Q1 witness collector (turns a run's artifacts into the judge's inputs)."""
import json
import os
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOL = os.path.join(RIG, "q1-witness.py")
JUDGE = os.path.join(RIG, "smc-load-verdict.py")
UCODE = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")


def build(tmp_path, fw=True, flags=1, log="", pad=True):
    d = tmp_path / "run"
    d.mkdir()
    uc = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC]
    blob = uc + (bytes(0x20000 - len(uc)) if pad else b"")
    (d / "smc-after.bin").write_bytes(blob)
    json.dump({"smc_firmware": fw, "smc_clock_on": True, "smc_pc_c": "0x20100"}, (d / "smc-after.json").open("w"))
    (d / "kdc-live.log").write_text(log)
    return d


def run(*args):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True)


def test_collector_then_judge_passes(tmp_path):
    d = build(tmp_path, flags=1)
    r = run(TOOL, str(d), "--flags", "0x1", "--stage", "upload-return")
    assert r.returncode == 0, r.stderr
    assert (d / "smc-sram.bin").stat().st_size == 0x1FDEC
    w = json.loads((d / "smc-witness.json").read_text())
    assert w["stage"] == "upload-return"
    v = run(JUDGE, str(d))
    assert v.returncode == 0, v.stdout


def test_the_default_stage_is_post_run_and_does_not_prove_the_load(tmp_path):
    """The collector reads the card after the guest has ended unless told otherwise,
    so its default must say so, and the judge must refuse that witness even when the
    image hashes exactly like the ucode."""
    d = build(tmp_path, flags=1)
    assert run(TOOL, str(d), "--flags", "0x1").returncode == 0
    w = json.loads((d / "smc-witness.json").read_text())
    assert w["stage"] == "post-run"
    v = run(JUDGE, str(d))
    assert v.returncode == 1
    assert "not taken at the uploader's return" in v.stdout


def test_flags_missing_grades_no(tmp_path):
    d = build(tmp_path)
    run(TOOL, str(d))
    v = run(JUDGE, str(d))
    assert v.returncode == 1
    assert "interrupts-enabled" in v.stdout


def test_smc_assert_line_collected(tmp_path):
    d = build(tmp_path, flags=1, log="\ncislands_hwmgr.c[2660] No proper smc firmware is found\n")
    run(TOOL, str(d), "--flags", "0x1")
    assert "2660" in (d / "asserts.txt").read_text()
    v = run(JUDGE, str(d))
    assert v.returncode == 1


def test_short_sram_input_error(tmp_path):
    d = build(tmp_path, pad=False)
    (d / "smc-after.bin").write_bytes(b"\0" * 0x100)
    r = run(TOOL, str(d))
    assert r.returncode == 2


def test_live_state_file_is_ingested(tmp_path):
    """The state can be captured after the guest in a live file; the collector reads
    fw/pc/moving from it and the FIRMWARE_FLAGS value from --flags."""
    import json as _json
    d = build(tmp_path)
    st = {"smc_clock_on": True, "smc_firmware": True, "smc_pc_c": "0x00020574",
          "smc_pc_moving": True, "FIRMWARE_FLAGS": "0x1"}
    (d / "smc-state-live.json").write_text(_json.dumps(st))
    r = run(TOOL, str(d), "--flags", "0x1")
    assert r.returncode == 0, r.stderr
    w = _json.loads((d / "smc-witness.json").read_text())
    assert w["fw"] is True and w["pc"] == "0x00020574" and w["pc_moving"] is True
