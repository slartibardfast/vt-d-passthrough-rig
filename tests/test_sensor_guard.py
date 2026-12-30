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


def sample(temp, duty, power, limit_raw=None):
    return {"temperature_mc": temp, "fan_duty_pct": duty, "power_w": power,
            "power_limit_raw": limit_raw}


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
    """Power is compared in the SMC's own units against the limit register the driver set, so no
    unit conversion can be wrong; the VBIOS value is named in the reason."""
    g = load()
    action, reason = g.decide(sample(70_000, 40, 1000, limit_raw=900), power_limit_w=216)
    assert action == "abort"
    assert "power" in reason.lower() and "216" in reason


def test_the_vbios_limit_is_the_default_and_216_w_arms():
    g = load()
    assert g.VBIOS_POWER_LIMIT_W == 216
    assert g.arm(g.VBIOS_POWER_LIMIT_W) == 216


def test_the_fan_duty_field_is_bits_nine_to_sixteen():
    """CG_THERMAL_STATUS__FDO_PWM_DUTY_MASK is 0x1FE00 at shift 9."""
    g = load()
    raw = 100 << 9
    assert (raw & g.DUTY_MASK) >> g.DUTY_SHIFT == 100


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
    """smu_7_1_1_sh_mask.h: CTF_TEMP is bits 9..17 (mask 0x3FE00, shift 9); the field's bit 9
    (0x200) means below range. The live card read 0x4A27 = 37 C, not 255 C."""
    g = load()
    assert g.decode_temperature(0x41 << 9) == 65_000
    assert g.decode_temperature(0x4A27) == 37_000
    assert g.decode_temperature(0xFFFFFFFF) >= g.ABORT_MC


def test_fan_duty_is_normalised_by_its_hundred_percent_value():
    g = load()
    assert g.decode_fan_percent(duty=128, duty100=255) == 50


class FakeBar:
    """A pair-2 register file, enough to exercise read_sample without a card."""

    def __init__(self, regs):
        self.regs = dict(regs)
        self.index = 0

    def wr(self, off, value):
        if off == 0x210:
            self.index = value
        else:
            self.regs[off] = value

    def rd(self, off):
        if off == 0x214:
            return self.regs.get(self.index, 0)
        return self.regs.get(off, 0)


def test_a_sample_is_read_and_decoded_through_pair_two():
    g = load()
    bar = FakeBar({
        0x80000004: 0,            # clock on
        0xC0300014: 65 << 9,      # CTF_TEMP bits 9..17: 65 C
        0xC0300008: 128 << 9,     # duty field bits 9..16
        0xC0300068: 255,          # 100% calibration
        0x3F9B4: 1000,            # live power, SMC units
        0x3F800: 1,
        0x3F850: 900,             # the limit the driver set
    })
    s = g.read_sample(bar)
    assert s["temperature_mc"] == 65_000
    assert s["fan_duty_pct"] == 50
    assert s["power_w"] == 1000 and s["power_limit_raw"] == 900


def test_a_sample_refuses_while_the_smc_clock_is_off():
    g = load()
    bar = FakeBar({0x80000004: 1})
    with pytest.raises(g.Refused) as e:
        g.read_sample(bar)
    assert "clock is off" in str(e.value)


def test_the_actuator_sends_stop_then_quit(tmp_path):
    """The actuator is the only thing that addresses QEMU; it sends stop, then quit, in order."""
    import socket as _socket
    import threading
    g = load()
    path = str(tmp_path / "mon.sock")
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    got = []

    def serve():
        conn, _ = srv.accept()
        with conn:
            conn.settimeout(3)
            try:
                while True:
                    data = conn.recv(64)
                    if not data:
                        break
                    got.append(data)
            except _socket.timeout:
                pass

    t = threading.Thread(target=serve)
    t.start()
    g.qemu_actuator(path)(g.Action("abort", "test"))
    t.join(5)
    srv.close()
    blob = b"".join(got)
    assert blob.startswith(b"stop\n")
    assert b"quit\n" in blob


def test_the_guard_logs_armed_after_its_first_valid_sample(capsys, monkeypatch):
    """The row judge reads the `armed:` line from the guard log; normal mode must write it."""
    g = load()
    bar = FakeBar({
        0x80000004: 0,
        0xC0300014: 40 << 9,
        0xC0300008: 50 << 9,
        0xC0300068: 255,
        0x3F9B4: 100,
        0x3F850: 900,
        0x3F800: 1,
    })
    monkeypatch.setattr(g, "open_bar", lambda: bar)
    assert g.main(["sensor-guard.py", "--once"]) == 0
    out = capsys.readouterr().out
    assert "armed: power limit" in out


def test_a_guard_abort_is_recorded_in_the_log(capsys, monkeypatch):
    g = load()
    bar = FakeBar({
        0x80000004: 0,
        0xC0300014: 96 << 9,       # 96 C, above the 95 C abort line
        0xC0300008: 50 << 9,
        0xC0300068: 255,
        0x3F9B4: 100,
        0x3F850: 900,
        0x3F800: 1,
    })
    monkeypatch.setattr(g, "open_bar", lambda: bar)
    assert g.main(["sensor-guard.py", "--print-only", "--once"]) == 1
    capsys.readouterr()


def test_a_decode_disabled_bar_is_a_refusal_not_a_traceback(monkeypatch):
    """Measured 2026-12-15: Bar.__init__ raised hawaii_cfg_reset.Refused out of main, Python exited
    1, and the runner read that as a threshold firing. It is a refusal (exit 2), retried."""
    g = load()
    import hawaii_cfg_reset

    def refuse():
        raise hawaii_cfg_reset.Refused("the device does not decode memory cycles")

    monkeypatch.setattr(g, "open_bar", refuse)
    assert g.main(["sensor-guard.py", "--print-only"]) == 2


def test_the_armed_line_survives_the_ladders_sigterm(tmp_path):
    """The ladder ends the guard with SIGTERM and the log is a file, so an unflushed line is lost.
    Measured 2026-12-29: hawaii-mc row 1 was guarded for its whole hold and logged no `armed:`."""
    import signal
    import subprocess
    import sys
    import time
    rig = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    script = tmp_path / "drive.py"
    script.write_text(
        "import importlib.util, sys\n"
        "sys.path.insert(0, %r)\n"
        "s = importlib.util.spec_from_file_location('g', %r)\n"
        "g = importlib.util.module_from_spec(s); s.loader.exec_module(g)\n"
        "g.open_bar = lambda *a: object()\n"
        "g.read_sample = lambda bar: {'temperature_mc': 40000, 'fan_duty_pct': 30,\n"
        "                             'power_w': 0, 'power_limit_raw': 0}\n"
        "sys.exit(g.main(['guard', '--print-only', '--interval', '0.1']))\n"
        % (rig, os.path.join(rig, "sensor-guard.py")))
    log = tmp_path / "guard.log"
    with open(log, "w") as f:
        p = subprocess.Popen([sys.executable, str(script)], stdout=f, stderr=subprocess.STDOUT)
        time.sleep(2)
        assert p.poll() is None, log.read_text()
        p.send_signal(signal.SIGTERM)
        p.wait(5)
    assert log.read_text().startswith("armed:")


# 2026-12-30: eleven boots of twenty-seven ran unguarded. The guard armed one second in, before QEMU's
# monitor existed, took junk SRAM for a power reading, failed to deliver its stop, and died with status 1,
# which the ladder reads as "a threshold fired and acted".

def with_registers(g, monkeypatch, **changed):
    regs = {0x80000004: 0, 0xC0300014: 40 << 9, 0xC0300008: 50 << 9, 0xC0300068: 255,
            0x3F800: 1, 0x3F9B4: 100, 0x3F850: 900}
    regs.update({int(k[1:], 16): v for k, v in changed.items()})

    class Bar:
        def wr(self, _reg, index):
            self.index = index

        def rd(self, _reg):
            return regs[self.index]
    monkeypatch.setattr(g, "open_bar", lambda *_a: Bar())
    return Bar()


def test_memory_without_firmware_is_not_a_power_reading(monkeypatch):
    g = load()
    s = g.read_sample(with_registers(g, monkeypatch, x3F800=0x5A5A5A5B, x3F9B4=2048904330, x3F850=1602646142))
    assert s["power_w"] is None and s["power_limit_raw"] is None
    assert g.decide(s)[0] == "ok"


def test_a_zero_limit_is_an_absent_reading_and_is_said(monkeypatch, capsys):
    """What the Hawaii firmware shows at these addresses: both words read 0."""
    g = load()
    with_registers(g, monkeypatch, x3F9B4=0, x3F850=0)
    assert g.main(["g", "--once"]) == 0
    assert "power is not readable" in capsys.readouterr().out


def test_an_undelivered_stop_is_not_a_threshold_that_acted(monkeypatch, tmp_path, capsys):
    g = load()
    with_registers(g, monkeypatch, xC0300014=96 << 9)
    monkeypatch.setenv("MON", str(tmp_path / "absent.sock"))
    assert g.main(["g", "--once"]) == 2, "status 1 tells the ladder to stop re-arming"
    assert "not delivered" in capsys.readouterr().err
