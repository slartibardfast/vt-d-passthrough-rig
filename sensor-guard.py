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
import os
import socket
import sys
import time

import hawaii_cfg_reset

BAR_RESOURCE = "/sys/bus/pci/devices/0000:02:00.0/resource5"

# SMC pair 2: the pair the miniport's single transport does not use.
SMC_IND_INDEX = 0x210
SMC_IND_DATA = 0x214
FIRMWARE_FLAGS = 0x3F800                 # reads 1 while the firmware runs
SMC_SYSCON_CLOCK_CNTL_0 = 0x80000004      # bit 0 set = the SMC clock is off

# Pinned indices, in the SMC indirect address space (the space the rig's own FIRMWARE_FLAGS read
# at 0x3F800 already uses). Sources: smu_7_1_1_d.h (the SMU 7 header that defines the CG block),
# smu_7_1_1_sh_mask.h for the fields, and smu7_thermal.c for the arithmetic:
#   ixCG_MULT_THERMAL_STATUS 0xC0300014  CTF_TEMP bits 9..17 (mask 0x3FE00, shift 9);
#   ixCG_THERMAL_STATUS      0xC0300008  FDO_PWM_DUTY bits 9..16;
#   ixCG_FDO_CTRL1           0xC0300068  FMAX_DUTY100 bits 0..7 (the 100% calibration);
#   ixGPU_POWER              0x3F9B4     live power, in the SMC's own fixed-point;
#   ixGPU_TDP_LIMIT          0x3F850     the limit the driver set from the VBIOS.
# Power is compared in the SMC's own units against the SMC's own limit register: both come from
# the same space, so no unit conversion can be wrong, and `arm` still holds the VBIOS ceiling.
SMC_INDICES = {
    "temperature": 0xC0300014,
    "fan_duty": 0xC0300008,
    "fan_duty100": 0xC0300068,
    "power": 0x3F9B4,
    "power_limit": 0x3F850,
}
CTF_TEMP_MASK = 0x3FE00
CTF_TEMP_SHIFT = 0x9
CTF_TEMP_VALUE = 0x1FF
CTF_BELOW_RANGE = 0x200
MAX_TEMP_READING = 255                   # SMU7_THERMAL_MAXIMUM_TEMP_READING, in C
DUTY_MASK = 0x1FE00                      # CG_THERMAL_STATUS__FDO_PWM_DUTY_MASK
DUTY_SHIFT = 0x9                         # CG_THERMAL_STATUS__FDO_PWM_DUTY__SHIFT
DUTY100_MASK = 0xFF                      # CG_FDO_CTRL1__FMAX_DUTY100_MASK
MILLIDEGREES_PER_C = 1000                # PP_TEMPERATURE_UNITS_PER_CENTIGRADES
# ATOM_PPLIB_POWERTUNE_Table_V1 at the extended header's usPowerTuneTableOffset, revid 1:
# usMaximumPowerDeliveryLimit 216 W, usTjMax 95 C (the 95 validates the offsets).
VBIOS_POWER_LIMIT_W = 216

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
    if power is not None and s.get("power_limit_raw") is not None and power > s["power_limit_raw"]:
        return "abort", ("live power %d is above the SMC's own TDP limit %d (the driver set it "
                         "from the VBIOS %d W)" % (power, s["power_limit_raw"], power_limit_w))
    if temp >= FAN_RISE_MC and (previous_duty is None or duty <= previous_duty):
        return "abort", ("temperature %d mC is past %d mC and the fan duty (%d%%) did not rise "
                         "from %s%%" % (temp, FAN_RISE_MC, duty, previous_duty))
    if temp >= STOP_LOAD_MC:
        return "stop-load", "temperature %d mC is at or above the %d mC stop line" % (temp, STOP_LOAD_MC)
    return "ok", None


def decode_temperature(raw):
    """CTF_TEMP is the field at bits 9..17 of CG_MULT_THERMAL_STATUS, in whole degrees C.

    smu_7_1_1_sh_mask.h: CTF_TEMP_MASK 0x3fe00, CTF_TEMP_SHIFT 9. The reference then checks
    bit 9 of the extracted field for below-range and masks the value to 0x1ff. Measured on the
    card 2026-12-15: raw 0x4a27 is 37 C. Reading bit 9 of the raw word instead saw every odd
    temperature as 255 C and aborted a good boot.
    """
    temp = (raw & CTF_TEMP_MASK) >> CTF_TEMP_SHIFT
    if temp & CTF_BELOW_RANGE:
        return MAX_TEMP_READING * MILLIDEGREES_PER_C
    return (temp & CTF_TEMP_VALUE) * MILLIDEGREES_PER_C


def decode_fan_percent(duty, duty100):
    """FDO_PWM_DUTY against FMAX_DUTY100, in percent (smu7_thermal.c does duty*255/duty100)."""
    if not duty100:
        raise Refused("the fan's 100% duty reads zero; the duty cannot be normalised")
    return int(duty * 100 // duty100)


def clock_is_on(bar):
    bar.wr(SMC_IND_INDEX, SMC_SYSCON_CLOCK_CNTL_0)
    return not (bar.rd(SMC_IND_DATA) & 1)


def open_bar(path=BAR_RESOURCE):
    """The card's BAR5. hawaii_cfg_reset.Bar is the rig's one reader; reuse it, do not re-invent it."""
    return hawaii_cfg_reset.Bar(path)


def read_sample(bar, indices=None):
    """One reading through pair 2. Refuses by name on an unpinned index."""
    indices = SMC_INDICES if indices is None else indices
    for name in ("temperature", "fan_duty", "fan_duty100", "power", "power_limit"):
        if indices.get(name) is None:
            raise Unpinned("the %s SMC index is not pinned; the guard will not read a guessed "
                           "address" % name)
    if bar is None:
        raise Refused("no BAR to read; the guard will not sample a card it cannot address")
    if not clock_is_on(bar):
        raise Refused("the SMC clock is off, so a pair-2 read is not guaranteed to fetch anything; "
                      "the guard arms only while the firmware's clock is on")
    values = {}
    for name, idx in indices.items():
        bar.wr(SMC_IND_INDEX, idx)
        values[name] = bar.rd(SMC_IND_DATA)
    # The power words are SMC memory, so they mean something only while firmware runs, and a limit of 0 is no
    # limit. Hawaii's firmware leaves both words 0 (2026-12-30): these addresses are another SMU's.
    bar.wr(SMC_IND_INDEX, FIRMWARE_FLAGS)
    if bar.rd(SMC_IND_DATA) != 1 or not values["power_limit"]:
        values["power"] = values["power_limit"] = None
    return {
        "temperature_mc": decode_temperature(values["temperature"]),
        "fan_duty_pct": decode_fan_percent((values["fan_duty"] & DUTY_MASK) >> DUTY_SHIFT,
                                           values["fan_duty100"] & DUTY100_MASK),
        "power_w": values["power"],                 # in the SMC's own units, not watts
        "power_limit_raw": values["power_limit"],
    }


def qemu_actuator(mon_sock):
    """QEMU stop, then quit, over the rig's monitor socket (run-driver.sh --monitor unix:...)."""
    def send(action):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(mon_sock)
            s.sendall(b"stop\n")
            time.sleep(0.5)
            s.sendall(b"quit\n")
            print("%s: stop and quit sent to %s (%s)" % (action.kind, mon_sock, action.reason))
    return send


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
    # The log is a file and the ladder ends this process with SIGTERM: an unflushed line is lost.
    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("--print-only", action="store_true")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--power-limit", type=int, default=VBIOS_POWER_LIMIT_W)
    a = ap.parse_args(argv[1:])
    try:
        limit = arm(a.power_limit)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    actuator = None if a.print_only else qemu_actuator(os.environ.get("MON", "mon.sock"))
    try:
        bar = open_bar()
    except (OSError, hawaii_cfg_reset.Refused) as e:
        print("refused: cannot open %s (%s)" % (BAR_RESOURCE, e), file=sys.stderr)
        return 2
    previous = None
    armed = False
    while True:
        try:
            s = read_sample(bar)
        except (Unpinned, Refused) as e:
            print("refused: %s" % e, file=sys.stderr)
            return 2
        if not armed:
            print("armed: power limit %d W, pair 2 (0x210/0x214), thresholds 90/95 C" % limit)
            if s["power_limit_raw"] is None:
                print("power is not readable: temperature and fan are the only live protection")
            armed = True
        action, reason = decide(s, previous, limit)
        try:
            act(Action(action, reason) if action != "ok" else None, a.print_only, actuator)
        except OSError as e:
            # Status 1 means the guest was stopped. Undelivered, the ladder must arm the guard again.
            print("refused: %s not delivered to QEMU (%s): %s" % (action, e, reason), file=sys.stderr)
            return 2
        if action != "ok":
            return 1
        previous = s["fan_duty_pct"]
        if a.once:
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
