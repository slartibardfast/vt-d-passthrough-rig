"""The card sensor guard (plan/0012#the-card-sensor-guard).

The decision core is pure and tested against synthetic readings; the thresholds are the plan's
(90 C stop the load, 95 C abort, fan duty must rise past 80 C, power above the VBIOS limit
aborts, and that limit must not exceed 300 W). Tests that would drive the launcher carry
PRINT_ONLY=1, and the guard's actuator is injectable so no test can address QEMU.

Sampling is fail-closed: the SMC indices the reader uses are pinned in one table, and an index
that is not pinned refuses the sample by name rather than reading a guessed address.
"""
import importlib.util
import os

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GUARD = os.path.join(RIG, "sensor-guard.py")


def load():
    spec = importlib.util.spec_from_file_location("sensor_guard", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample(temp, duty, power):
    return {"temperature_mc": temp, "fan_duty_pct": duty, "power_w": power}


def test_a_cool_card_is_ok():
    g = load()
    assert g.decide(sample(70_000, 40, 200), previous_duty=35) == ("ok", None)


def test_ninety_degrees_stops_the_load():
    g = load()
    action, reason = g.decide(sample(90_000, 60, 200), previous_duty=55)
    assert action == "stop-load"
    assert "90" in reason


def test_ninety_five_degrees_aborts():
    g = load()
    action, reason = g.decide(sample(95_000, 70, 200), previous_duty=65)
    assert action == "abort"
    assert "95" in reason


def test_a_fan_that_does_not_rise_past_eighty_aborts():
    g = load()
    action, reason = g.decide(sample(80_500, 30, 200), previous_duty=30)
    assert action == "abort"
    assert "fan" in reason.lower()


def test_a_rising_fan_past_eighty_is_not_an_abort():
    g = load()
    assert g.decide(sample(80_500, 45, 200), previous_duty=30) == ("ok", None)


def test_power_above_the_limits_aborts():
    g = load()
    action, reason = g.decide(sample(70_000, 40, 301))
    assert action == "abort"
    assert "power" in reason.lower()


def test_a_power_limit_above_three_hundred_refuses_to_arm():
    g = load()
    with pytest.raises(g.Refused) as e:
        g.arm(power_limit_w=320)
    assert "300" in str(e.value)


def test_an_unpinned_index_refuses_the_sample():
    g = load()
    with pytest.raises(g.Unpinned) as e:
        g.read_sample(bar=None, indices={"temperature": None, "fan_duty": 0x1, "power": 0x2})
    assert "temperature" in str(e.value)


def test_print_only_never_addresses_qemu(tmp_path):
    """The actuator is a seam; under print-only it records what it *would* do and calls nothing."""
    g = load()
    acts = []
    g.act(g.Action("stop", "test"), print_only=True, act=lambda a: acts.append(a))
    assert acts == []


def test_temperature_is_decoded_from_ctf_temp():
    """smu7_thermal.c: CTF_TEMP is bits 0..8 in whole degrees, and bit 9 means below range."""
    g = load()
    assert g.decode_temperature(0x41) == 65_000
    assert g.decode_temperature(0x200) == g.MAX_TEMP_READING * 1000


def test_fan_duty_is_normalised_by_its_hundred_percent_value():
    g = load()
    assert g.decode_fan_percent(duty=128, duty100=255) == 50
