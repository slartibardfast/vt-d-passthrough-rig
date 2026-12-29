"""The hang cross-tabulation's three facts (plan/0012, call/0068)."""
import importlib.util
import os

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
spec = importlib.util.spec_from_file_location("crosstab", os.path.join(RIG, "hang-crosstab.py"))
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)
PAYLOAD = b"\x12\x34" * 32


def image(low, high, slot=PAYLOAD):
    b = bytearray(hc.SLOT + 0x100)
    b[hc.SMC_LOW], b[hc.SMC_HIGH] = low, high
    b[hc.SLOT:hc.SLOT + len(slot)] = slot
    return bytes(b)


def test_a_driver_loads_hawaii_only_with_both_the_bound_and_the_image():
    assert hc.loads_hawaii(image(0x28, 0x3C), PAYLOAD)
    assert hc.loads_hawaii(image(0x14, 0x79), PAYLOAD)
    assert not hc.loads_hawaii(image(0x14, 0x28), PAYLOAD)
    assert not hc.loads_hawaii(image(0x14, 0x79, b"\0" * 64), PAYLOAD)


def test_the_refusal_is_told_from_the_other_lines():
    assert hc.powerplay("cislands_hwmgr.c[6179] cislands_hwmgr.c[6696]") == "aborts"
    assert hc.powerplay("cislands_hwmgr.c[6696]") == "continues"
    assert hc.powerplay("") == "silent"


def test_the_recorded_boots_that_loaded_the_firmware_never_hung():
    runs = os.path.join(RIG, "work", "runs")
    if not (os.path.isdir(runs) and os.path.exists(hc.smc_image_match.DEFAULT_UCODE)):
        pytest.skip("the recorded runs are not on this machine")
    payload = hc.smc_image_match.payload_of(hc.smc_image_match.DEFAULT_UCODE)
    table, _ = hc.crosstab(runs, payload)
    loaded = [c for k, c in table.items() if k[:3] == ("continues", "loads", "firmware")]
    silent = [c for k, c in table.items() if k[0] == "continues" and k[2] == "none"]
    if sum(c["ended"] for c in loaded) < 60:
        pytest.skip("the attribution row's runs are not on this machine")
    assert sum(c["hung"] for c in loaded) == 0
    assert sum(c["hung"] for c in silent) >= 30
