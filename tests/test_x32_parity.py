"""The x32 peer-site translation table is generated, not hand-kept.

`x32-parity.py` probes every peer site against the five binaries of the
transplant chain (stock pack3, stageE, the C-E candidate, table-full, hawaii-link) and the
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
    os.path.join(RIG, "work", "candidates", "hawaii-link.sys"),
    os.path.join(RIG, "work", "candidates", "hawaii-tiling.sys"),
    os.path.join(RIG, "work", "candidates", "hawaii-fan.sys"),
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


@pytest.mark.skipif(not all(os.path.exists(p) for p in INPUTS),
                    reason="transplant-chain images not ingested")
def test_the_whole_port_carries_the_capability_struct():
    """max_tile_pipes is the field that reads 4 in stock and 16 in the peer's build."""
    lines = [l.split("\t") for l in open(TSV).read().splitlines()]
    cap = next(l for l in lines if l[0].startswith("cap struct"))
    assert cap[1] == "0x226D1C"
    assert "stock=MISSING" in cap[3] and "hawaii-link=ok" in cap[3]


@pytest.mark.skipif(not all(os.path.exists(p) for p in INPUTS),
                    reason="transplant-chain images not ingested")
def test_the_descriptor_redirect_is_reported_unreached_where_the_walk_is_skipped():
    """Stage D turned the branch before the walk (file 0x8EDF3) into a jump over it. The walk has no other entry
    and is the reader's only caller, so on those builds the redirect changes nothing. It is the walk over the
    memory-bank table, and skipping it is what scrambled every AMD desktop."""
    rows = {l.split("\t")[0]: l.split("\t")[3] for l in open(TSV).read().splitlines()}
    for item in ("descriptor redirect P1", "reader P2"):
        assert rows[item] == ("stock=replaced stageE=unreached combined=ok,unreached "
                              "table-full=ok,unreached hawaii-link=unreached hawaii-tiling=replaced hawaii-fan=replaced"), item
    broken = "stageE=MISSING combined=MISSING table-full=MISSING hawaii-link=MISSING hawaii-tiling=ok hawaii-fan=ok"
    assert rows["bank table pointer"] == "stock=ok " + broken
    assert rows["raster SE-pair half"] == "stock=MISSING " + broken


@pytest.mark.skipif(not all(os.path.exists(p) for p in INPUTS),
                    reason="transplant-chain images not ingested")
def test_the_final_build_misses_no_peer_site():
    """Each site is the peer's value, or replaced by a named edit of ours, or never reached."""
    lines = [l.split("\t") for l in open(TSV).read().splitlines()]
    states = [next(x for x in l[3].split() if x.startswith("hawaii-fan=")) for l in lines
              if "hawaii-fan=" in l[3]]
    assert len(states) >= 12
    assert not [x for x in states if x.endswith(("=MISSING", "=err"))]
