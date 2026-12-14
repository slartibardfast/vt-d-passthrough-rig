"""The stageE base-edits inventory regenerates (no changed byte left unnamed).

Every changed range between stock pack3 x64 and stageE is emitted with its
size, its introducing stage (through stageC-full and stageD when present),
and its named site. The test regenerates and compares to the committed
table; stock and stageE must hash to their recorded digests.
"""
import hashlib
import os
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOL = os.path.join(RIG, "base-edits.py")
TSV = os.path.join(RIG, "work", "rea", "base-edits.generated.tsv")
STOCK = os.path.join(RIG, "work", "rea", "pack3-x64-ati2mtag.sys")
STAGE_E = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
STOCK_SHA = "4ace20660e4ebbbc7d221788485396521c5b9b0ea17609438a52d60ebb90509a"
STAGE_E_SHA = "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5"


def test_hashes_pin_the_parents():
    pytest.importorskip("pytest")
    for path, want in ((STOCK, STOCK_SHA), (STAGE_E, STAGE_E_SHA)):
        if not os.path.exists(path):
            pytest.skip("images not ingested; the inventory is not faked")
        assert hashlib.sha256(open(path, "rb").read()).hexdigest() == want


@pytest.mark.skipif(not (os.path.exists(STOCK) and os.path.exists(STAGE_E)),
                    reason="images not ingested; the inventory is not faked")
def test_generated_inventory_matches():
    out = subprocess.run([sys.executable, TOOL], capture_output=True, text=True,
                         cwd=RIG, check=True).stdout
    assert out == open(TSV).read()
    rows = [l.split("\t") for l in out.splitlines()[1:]]
    assert len(rows) == 6                                   # the measured six ranges
    assert sum(int(r[1]) for r in rows) >= 396              # at least the 396 measured bytes
    assert all(r[3] and r[3] != "?" for r in rows)          # every range is named
