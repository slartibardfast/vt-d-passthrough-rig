"""The x32 peer-site translation table is generated, not hand-kept.

`x32-parity.py` probes every peer site against the four binaries of the
transplant chain (stock pack3, stageE, the C-E candidate, table-full) and the
committed table in work/rea/x32-parity.generated.tsv is exactly its output.
The test regenerates and compares, skip-if-any-input-is-missing, so a table
edit that the binaries do not support fails here.
"""
import os
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOL = os.path.join(RIG, "x32-parity.py")
TSV = os.path.join(RIG, "work", "rea", "x32-parity.generated.tsv")
INPUTS = [
    os.path.join(RIG, "work", "rea", "pack3-x64-ati2mtag.sys"),
    os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys"),
    os.path.join(RIG, "work", "candidates", "combined-ati2mtag.sys"),
    os.path.join(RIG, "work", "candidates", "combined-hawaii-table-full.sys"),
    os.path.join(RIG, "fixtures", "graft", "donor-smc-win7-14.4.bin"),
]


@pytest.mark.skipif(not all(os.path.exists(p) for p in INPUTS),
                    reason="transplant-chain images not ingested; the table is not faked")
def test_generated_table_matches_the_binaries():
    out = subprocess.run([sys.executable, TOOL], capture_output=True, text=True,
                         cwd=RIG, check=True).stdout
    committed = open(TSV).read()
    assert out == committed


@pytest.mark.skipif(not all(os.path.exists(p) for p in INPUTS),
                    reason="transplant-chain images not ingested")
def test_the_checker_oracle_is_table_full_not_the_base():
    """check-engine-table.py asserts table-full's site set; the C-E driver
    carries only a subset (the switch, the caps and the branch are absent)."""
    r = subprocess.run([sys.executable, "check-engine-table.py",
                        "work/candidates/combined-ati2mtag.sys"],
                       capture_output=True, text=True, cwd=RIG)
    assert r.returncode == 1
    assert "device switch is 2d 40 66 00 00" in r.stdout
    r = subprocess.run([sys.executable, "check-engine-table.py",
                        "work/candidates/combined-hawaii-table-full.sys"],
                       capture_output=True, text=True, cwd=RIG)
    assert r.returncode == 0
