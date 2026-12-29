"""The register-landing judge (plan/0012#the-register-landing-checks-on-hardware)."""
import importlib.util
import json
import os
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TOOL = os.path.join(RIG, "register-landing.py")
spec = importlib.util.spec_from_file_location("landing", TOOL)
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)
ROWS = rl.table()


class Bar:
    """Reads only: a write would be an attribute error."""
    def __init__(self, values):
        self.values = values

    def rd(self, off):
        return self.values[off]


def good():
    return rl.take(Bar({r["offset"]: r["expected"] for r in ROWS}), ROWS)


def test_the_table_is_well_formed():
    assert len({r["name"] for r in ROWS}) == len({r["offset"] for r in ROWS}) == len(ROWS)
    assert all(r["expected"] & ~r["mask"] == 0 for r in ROWS if r["mask"] != 0x73773777)
    assert {r["kind"] for r in ROWS} == set(rl.KINDS)


def test_the_expected_values_land():
    assert rl.judge(good(), ROWS)[:2] == (True, False)


@pytest.mark.parametrize("kind,ok", [("landing", False), ("golden", True), ("recorded", True)])
def test_only_a_landing_row_fails_the_judge(kind, ok):
    row = next(r for r in ROWS if r["kind"] == kind)
    reading = good()
    reading[row["name"]]["value"] = "0x%08X" % (row["expected"] ^ (row["mask"] & -row["mask"]))
    assert rl.judge(reading, ROWS)[0] is ok


def test_a_missing_landing_row_and_a_dead_path_do_not_land():
    reading = good()
    del reading["GB_ADDR_CONFIG"]
    assert rl.judge(reading, ROWS)[0] is False
    dead = rl.take(Bar({r["offset"]: 0xFFFFFFFF for r in ROWS}), ROWS)
    assert rl.judge(dead, ROWS)[:2] == (False, True)


def test_the_cli_judges_a_file_and_refuses_to_overwrite(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"regs": good()}))
    r = subprocess.run([sys.executable, TOOL, "judge", str(p)], capture_output=True, text=True)
    assert r.returncode == 0 and "verdict: LANDED" in r.stdout
    r = subprocess.run([sys.executable, TOOL, "read", "--out", str(p)], capture_output=True, text=True)
    assert r.returncode == 2 and "refused" in r.stderr
