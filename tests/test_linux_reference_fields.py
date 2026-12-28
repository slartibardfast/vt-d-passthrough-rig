"""The Linux reference's SMC/DPM fields, reported from recorded files (plan/0012#the-amdgpu-reference-for-smc-load-and-dpm).

The task asks the judge to report the SMC load sequence, the SRAM image range and hash, the DPM
tables and the boost sclk from the existing evidence. Two of those are present in recorded files and
two are not; the report says which, and names what a reference boot would have to capture, rather
than inventing values.
"""
import hashlib
import os
import re
import struct
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOL = os.path.join(RIG, "check-linux-reference.py")
UCODE = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")
EVIDENCE = os.path.join(RIG, "work", "evidence", "amdgpu-init-map.txt")


def run(*args):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True)


def test_the_report_names_the_image_range_and_hash():
    if not os.path.exists(UCODE):
        pytest.skip("the ucode is not on this machine")
    r = run(EVIDENCE, "--fields")
    assert r.returncode == 0, r.stdout + r.stderr
    blob = open(UCODE, "rb").read()
    size, offset = struct.unpack_from("<II", blob, 20)
    payload_sha = hashlib.sha256(blob[offset:offset + size]).hexdigest()
    assert "smc-image:" in r.stdout
    assert "load=0x20000" in r.stdout
    assert "size=0x%x" % size in r.stdout
    assert payload_sha[:16] in r.stdout


def test_the_report_marks_the_missing_dpm_and_sclk_fields():
    if not os.path.exists(UCODE):
        pytest.skip("the ucode is not on this machine")
    if not os.path.exists(EVIDENCE):
        pytest.skip("the recorded evidence is not on this machine")
    r = run(EVIDENCE, "--fields")
    assert r.returncode == 0
    assert re.search(r"dpm-tables:\s*MISSING", r.stdout)
    assert re.search(r"boost-sclk:\s*MISSING", r.stdout)


def test_the_report_reads_the_smc_state_the_evidence_carries():
    if not os.path.exists(UCODE):
        pytest.skip("the ucode is not on this machine")
    if not os.path.exists(EVIDENCE):
        pytest.skip("the recorded evidence is not on this machine")
    r = run(EVIDENCE, "--fields")
    assert "smc-state:" in r.stdout
    assert "pc=0x0" in r.stdout
