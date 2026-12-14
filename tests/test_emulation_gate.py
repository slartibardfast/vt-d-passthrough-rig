"""The emulation gate (plan/0012#the-emulation-gate-before-every-boot).

Every boot runs the candidate's touched functions through the harness first. The gate's
job is narrow and mechanical: refuse a candidate whose emulation fails, so a corrupted
patch never spends a card session. It is not Q1's judge - the ucode identity is
`smc-load-verdict.py`'s - so its checks hold for the unpatched base and for any candidate
alike:

  - the family guard executes to its reject on a tag below the low bound;
  - the same guard's accept path reaches the pre-check call with the image table;
  - `CIslands_UploadSMCFirmware` copies exactly the source region its descriptor names.

The seeded fault is an invalid opcode at the guard's entry, which is what a slipped patch
looks like to the CPU.
"""
import os
import shutil
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GATE = os.path.join(RIG, "emulation-gate.py")
BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")
GUARD_ENTRY_FILE = 0xFEEB4        # push rbx


def run(*args):
    return subprocess.run([sys.executable, GATE, *args], capture_output=True, text=True)


def test_the_gate_passes_the_unpatched_base():
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    r = run(BASE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS" in r.stdout
    assert "guard-reject" in r.stdout and "smc-copy" in r.stdout


def test_the_gate_passes_the_smc_load_candidate():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the candidate is not built on this machine")
    r = run(CANDIDATE)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_gate_refuses_a_seeded_faulty_candidate(tmp_path):
    """One invalid opcode at the guard's entry is enough: the gate must refuse."""
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    faulty = tmp_path / "faulty.sys"
    shutil.copyfile(BASE, faulty)
    data = bytearray(faulty.read_bytes())
    data[GUARD_ENTRY_FILE] = 0xFF       # was 0x53 (push rbx)
    faulty.write_bytes(bytes(data))
    r = run(str(faulty))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "guard-reject" in r.stdout


def test_input_error(tmp_path):
    r = run(str(tmp_path / "absent.sys"))
    assert r.returncode == 2


def test_a_channel_build_is_gated_before_the_image_is_copied():
    """The gate is enforced where a candidate becomes a channel: a refused candidate must
    never reach the image. This pins the order in the build script (the script needs sudo to
    mount, so the test reads it rather than running it)."""
    script = open(os.path.join(RIG, "channel-image.sh")).read()
    gate = script.index('emulation-gate.py" "$CANDIDATE"')
    copy = script.index('cp "$BASE_CHANNEL" "$OUT"')
    assert gate < copy, "the gate must run before the base channel is copied"
