#!/usr/bin/env python3
"""sensor-guard.py - sample the card and enforce the plan's safety thresholds
(plan/0012#the-card-sensor-guard).

Reads temperature, fan duty and power once a second through SMC pair 2 (`0x210`/`0x214`), which
the miniport does not use (one transport, pair 0 - see work/rea/smc-load-delta-notes.md), and
turns a breach into QEMU stop then quit.

Thresholds, from plan/0012 "The superset direction":
  stop the load at 90 C;
  abort at 95 C;
  abort when the fan duty does not rise past 80 C;
  abort above the VBIOS MaximumPowerDeliveryLimit, which must not exceed 300 W.

Two refusals are deliberate. A power limit above 300 W refuses to arm: the card's 6+8-pin budget
is 300 W and a VBIOS that names more is a fact dc has to see. And an SMC index that is not pinned
refuses the sample by name; the guard never reads a guessed address, because a guard that samples
the wrong register reports a comfortable card that may not be comfortable.

Usage: sensor-guard.py [--print-only] [--interval S] [--once] [--power-limit W] [--stop-socket P]
       Status 0 while every sample is within the thresholds, 1 when a threshold fires, 2 on refusal.
"""
import argparse
import sys
import time

BAR_RESOURCE = "/sys/bus/pci/devices/0000:02:00.0/resource5"

# SMC pair 2: the pair the miniport's single transport does not use.
SMC_IND_INDEX = 0x210
SMC_IND_DATA = 0x214

# Pinned indices, in the SMC indirect address space (the space the rig's own FIRMWARE_FLAGS read
# at 0x3F800 already uses). From smu_7_0_0_d.h / smu_7_1_1_d.h and smu7_thermal.c:
#   ixCG_MULT_THERMAL_STATUS 0xC0300014, CTF_TEMP = bits 0..8, bit 9 = below the readable range;
#   ixCG_FDO_CTRL1           0xC0300068, FMAX_DUTY100 = bits 0..7 (the 100% calibration).
# None means "not established yet", and sampling refuses rather than guessing.
SMC_INDICES = {
    "temperature": 0xC0300014,
    "fan_duty": None,                    # CG_THERMAL_STATUS.FDO_PWM_DUTY index not yet pinned
    "power": None,                       # ixGPU_POWER units not yet pinned
}
CTF_TEMP_MASK = 0x1FF
CTF_BELOW_RANGE = 0x200
MAX_TEMP_READING = 255                   # SMU7_THERMAL_MAXIMUM_TEMP_READING, in C
DUTY100_MASK = 0xFF
MILLIDEGREES_PER_C = 1000                # PP_TEMPERATURE_UNITS_PER_CENTIGRADES

STOP_LOAD_MC = 90_000
ABORT_MC = 95_000
FAN_RISE_MC = 80_000
POWER_MAX_W = 300


class Refused(Exception):
    """The guard will not arm."""


class Unpinned(Exception):
    """An SMC index the reader needs is not established."""


class Action:
    def __init__(self, kind, reason):
        self.kind = kind
        self.reason = reason

    def __repr__(self):
        return "Action(%s, %r)" % (self.kind, self.reason)


def arm(power_limit_w):
    if power_limit_w is None:
        raise Refused("the VBIOS MaximumPowerDeliveryLimit is not established; the guard will not "
                      "arm on a guessed limit")
    if power_limit_w > POWER_MAX_W:
        raise Refused("the VBIOS MaximumPowerDeliveryLimit is %d W, above the %d W budget of a "
                      "6+8-pin card; dc must see this before any boot"
                      % (power_limit_w, POWER_MAX_W))
    return power_limit_w


def decide(s, previous_duty=None, power_limit_w=POWER_MAX_W):
    """The pure decision: (action, reason), where action is ok, stop-load or abort."""
    temp = s["temperature_mc"]
    duty = s["fan_duty_pct"]
    power = s["power_w"]
    if temp >= ABORT_MC:
        return "abort", "temperature %d mC is at or above the %d mC abort line" % (temp, ABORT_MC)
    if power > power_limit_w:
        return "abort", "power %d W is above the %d W limit" % (power, power_limit_w)
    if temp >= FAN_RISE_MC and (previous_duty is None or duty <= previous_duty):
        return "abort", ("temperature %d mC is past %d mC and the fan duty (%d%%) did not rise "
                         "from %s%%" % (temp, FAN_RISE_MC, duty, previous_duty))
    if temp >= STOP_LOAD_MC:
        return "stop-load", "temperature %d mC is at or above the %d mC stop line" % (temp, STOP_LOAD_MC)
    return "ok", None


def decode_temperature(raw):
    """CTF_TEMP is whole degrees C; the plan's thresholds are millidegrees."""
    if raw & CTF_BELOW_RANGE:
        return MAX_TEMP_READING * MILLIDEGREES_PER_C
    return (raw & CTF_TEMP_MASK) * MILLIDEGREES_PER_C


def decode_fan_percent(duty, duty100):
    """FDO_PWM_DUTY against FMAX_DUTY100, in percent (smu7_thermal.c does duty*255/duty100)."""
    if not duty100:
        raise Refused("the fan's 100% duty reads zero; the duty cannot be normalised")
    return int(duty * 100 // duty100)


def read_sample(bar, indices=None):
    """One reading through pair 2. Refuses by name on an unpinned index."""
    indices = SMC_INDICES if indices is None else indices
    for name in ("temperature", "fan_duty", "power"):
        if indices.get(name) is None:
            raise Unpinned("the %s SMC index is not pinned; the guard will not read a guessed "
                           "address" % name)
    if bar is None:
        raise Refused("no BAR to read; the guard will not sample a card it cannot address")
    values = {}
    for name, idx in indices.items():
        bar.wr(SMC_IND_INDEX, idx)
        values[name] = bar.rd(SMC_IND_DATA)
    return {
        "temperature_mc": decode_temperature(values["temperature"]),
        "fan_duty_pct": decode_fan_percent(values["fan_duty"] & DUTY100_MASK,
                                           values.get("fan_duty100", 0xFF)),
        "power_w": values["power"],
    }


def act(action, print_only, act=None):
    """Carry out a breach: QEMU stop, then quit. Never called under print-only."""
    if action is None or action.kind == "ok":
        return
    if print_only:
        print("print-only: would %s (%s)" % (action.kind, action.reason))
        return
    if act is not None:
        act(action)
        return
    raise Refused("no actuator is configured; the launcher must pass one, because the guard will "
                  "not guess where QEMU's monitor is")


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--print-only", action="store_true")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--power-limit", type=int, default=None)
    a = ap.parse_args(argv[1:])
    try:
        limit = arm(a.power_limit)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    if a.print_only:
        print("armed: power limit %d W, pair 2 (0x210/0x214), thresholds 90/95 C" % limit)
    previous = None
    while True:
        try:
            s = read_sample(None)
        except (Unpinned, Refused) as e:
            print("refused: %s" % e, file=sys.stderr)
            return 2
        action, reason = decide(s, previous, limit)
        act(Action(action, reason) if action != "ok" else None, a.print_only)
        if action != "ok":
            return 1
        previous = s["fan_duty_pct"]
        if a.once:
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
