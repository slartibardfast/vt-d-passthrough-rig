"""The Q1 witness collector (turns a run's artifacts into the judge's inputs)."""
import json
import os
import struct
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOL = os.path.join(RIG, "q1-witness.py")
JUDGE = os.path.join(RIG, "smc-load-verdict.py")
UCODE = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")

# The collector binds the card's own ucode (sha256 a281f69e608fe0492458164380729655
# d86abd34280fe9d1cd35f07f7fb57236); real firmware is not committed.
UCODE_SHA256 = "a281f69e608fe0492458164380729655d86abd34280fe9d1cd35f07f7fb57236"
pytestmark = pytest.mark.skipif(
    not os.path.exists(UCODE),
    reason="the real ucode work/linux-reference/hawaii_smc.bin (sha256 %s) is absent; "
           "real firmware is not committed" % UCODE_SHA256)


def build(tmp_path, fw=True, flags=1, log="", pad=True):
    d = tmp_path / "run"
    d.mkdir()
    uc = open(UCODE, "rb").read()[0x100:0x100 + 0x1FDEC]
    # the read stores register words little-endian; the ucode file is a big-endian stream (call/0066)
    uc = struct.pack("<%dI" % (len(uc) // 4), *struct.unpack(">%dI" % (len(uc) // 4), uc))
    blob = uc + (bytes(0x20000 - len(uc)) if pad else b"")
    (d / "smc-after.bin").write_bytes(blob)
    json.dump({"smc_firmware": fw, "smc_clock_on": True, "smc_pc_c": "0x20100"}, (d / "smc-after.json").open("w"))
    (d / "kdc-live.log").write_text(log)
    return d


def run(*args):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True)


EVIDENCE = {
    "ruling": "dc 2026-12-14: the evidence chain",
    "candidate_sha256": "dc8d2651" + "0" * 56,
    "descriptor": {"count": 1, "load": 0x20000, "size": 0x1FDEC, "source": 0x32C120},
    "emulation": {"ucode_sha256": "9eac7983d0a96d60a887b1da00874968e85191bdddea8d2da5dbae6e44990503",
                  "equal": True},
}


def test_collector_then_judge_passes(tmp_path):
    d = build(tmp_path, flags=1)
    r = run(TOOL, str(d), "--flags", "0x1", "--stage", "upload-return")
    assert r.returncode == 0, r.stderr
    assert (d / "smc-sram.bin").stat().st_size == 0x1FDEC
    w = json.loads((d / "smc-witness.json").read_text())
    assert w["stage"] == "upload-return"
    (d / "smc-load-evidence.json").write_text(json.dumps(EVIDENCE))
    v = run(JUDGE, str(d))
    assert v.returncode == 0, v.stdout


def test_the_default_stage_is_post_run_and_the_judge_needs_the_chain(tmp_path):
    """The collector records where it read; the stage is provenance now, not the bar.
    The judge refuses a run with no evidence chain and names what is missing."""
    d = build(tmp_path, flags=1)
    assert run(TOOL, str(d), "--flags", "0x1").returncode == 0
    w = json.loads((d / "smc-witness.json").read_text())
    assert w["stage"] == "post-run"
    v = run(JUDGE, str(d))
    assert v.returncode == 1
    assert "no smc-load-evidence.json" in v.stdout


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
