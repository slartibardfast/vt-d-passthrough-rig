#!/usr/bin/env python3
"""Read sclk, mclk and the current DPM level through an unused SMC index/data pair.

The SMC exposes its current clocks and DPM state in TARGET_AND_CURRENT_PROFILE_INDEX
(0xC0200014, radeon/cikd.h:115) through the same BAR5 indirect index/data pairs the driver
uses (0x200..0x21C, emulated as SMCBus/SMCModel). The fields are the ones smu_7_0_1_sh_mask.h
names on the register:

  CURRENT_STATE (DPM level)  bits 4..7   mask 0xf0     CURRENT_STATE_MASK / SHIFT 4
  CURR_MCLK_INDEX            bits 8..11  mask 0xf00    CURR_MCLK_INDEX_MASK / SHIFT 8
  CURR_SCLK_INDEX            bits 16..20 mask 0x1f0000 CURR_SCLK_INDEX_MASK / SHIFT 16

A read is one write of 0xC0200014 to the pair's index register followed by a read of the
pair's data register. The sampler never writes a data port, and it writes only its selected
pair's index register. The register-access census (work/rea/smc-pair-sites.tsv) has all 99
driver access sites on pair 0 (0x200/0x204), so pair 0 is refused; pair 1 (0x208/0x20C) is
the default and pairs 2 and 3 are selectable.

The card read runs only with --live, while a guest holds the card (dc's standing authorization,
2026-12-29). It refuses when the SMC clock is off, because an indirect read is then not guaranteed
to fetch anything. The offline path decodes supplied profile words and the sampling core runs
against smc_model.SMCModel. Pair 2
(0x210/0x214) is the sensor-guard's live pair, so the live wiring keeps to pair 1 (the default)
or another free pair, never two readers on one pair.

Usage: clock_sampler.py --out FILE --words 0x30210[,0x10000...] [--pair N]
       clock_sampler.py --out FILE --live --pair N --samples N --interval SECONDS
"""
import argparse
import datetime
import json
import os
import sys
import time

PROFILE_INDEX = 0xC0200014
SYSCON_CLOCK_CNTL_0 = 0x80000004      # cikd.h SMC_SYSCON_CLOCK_CNTL_0; CK_DISABLE is bit 0
CURRENT_STATE_MASK = 0xF0
CURRENT_STATE_SHIFT = 4
CURR_MCLK_INDEX_MASK = 0xF00
CURR_MCLK_INDEX_SHIFT = 8
CURR_SCLK_INDEX_MASK = 0x1F0000
CURR_SCLK_INDEX_SHIFT = 16

BAR5_PAIR_BASE = 0x200
PAIR_STRIDE = 8
BAR5_PAIRS = 4
# work/rea/smc-pair-sites.tsv: every driver access site (99 rows) is pair 0, 0x200/0x204.
DRIVER_USED_PAIRS = frozenset({0})


class PairRefused(ValueError):
    """The selected pair is the driver's or outside the BAR5 index/data pair window."""


def pair_offsets(pair):
    """Return (index_reg, data_reg) for a BAR5 SMC pair, refusing any pair the driver uses."""
    if not isinstance(pair, int) or isinstance(pair, bool) or pair < 0 or pair >= BAR5_PAIRS:
        raise PairRefused("pair %r is outside the %d BAR5 SMC pairs at 0x%x..0x%x"
                          % (pair, BAR5_PAIRS, BAR5_PAIR_BASE,
                             BAR5_PAIR_BASE + BAR5_PAIRS * PAIR_STRIDE - 1))
    index_reg = BAR5_PAIR_BASE + pair * PAIR_STRIDE
    data_reg = index_reg + 4
    if pair in DRIVER_USED_PAIRS:
        raise PairRefused(
            "pair %d (index 0x%x / data 0x%x) is used by the driver per the register census "
            "(work/rea/smc-pair-sites.tsv: all 99 sites pair 0); choose an unused pair"
            % (pair, index_reg, data_reg))
    return index_reg, data_reg


def decode_profile_index(word):
    """Decode the current profile index word into DPM level and clock indices."""
    word = int(word) & 0xFFFFFFFF
    return {
        "raw": word,
        "dpm_level": (word & CURRENT_STATE_MASK) >> CURRENT_STATE_SHIFT,
        "sclk_index": (word & CURR_SCLK_INDEX_MASK) >> CURR_SCLK_INDEX_SHIFT,
        "mclk_index": (word & CURR_MCLK_INDEX_MASK) >> CURR_MCLK_INDEX_SHIFT,
    }


def parse_profile_word(text):
    """Parse a profile-index word given as a hex or decimal string (or an int)."""
    if isinstance(text, int) and not isinstance(text, bool):
        return text & 0xFFFFFFFF
    s = str(text).strip()
    if not s:
        raise ValueError("empty profile word")
    try:
        if s.lower().startswith("0x"):
            return int(s, 16) & 0xFFFFFFFF
        return int(s, 10) & 0xFFFFFFFF
    except ValueError:
        raise ValueError("not a profile index word: %r" % (text,))


def sample_once(bus, pair=1):
    """Read TARGET_AND_CURRENT_PROFILE_INDEX through the selected pair.

    Writes the profile index to the pair's index register, then reads the pair's data
    register. No other write is made: no data port write, and no other pair touched.
    """
    index_reg, data_reg = pair_offsets(pair)
    bus.write(index_reg, PROFILE_INDEX, 4)
    raw = bus.read(data_reg, 4)
    out = decode_profile_index(raw)
    out["pair"] = pair
    out["profile_index"] = PROFILE_INDEX
    return out


def format_sample(bus, sample, pair=1, now=None, state=None):
    """Attach timestamp and the model's SMC state (when the bus carries one) for the series."""
    epoch = time.time() if now is None else float(now)
    stamp = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    row = {
        "timestamp": stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "epoch": epoch,
        "pair": pair,
        "address": PROFILE_INDEX,
        "raw": sample["raw"],
        "dpm_level": sample["dpm_level"],
        "sclk_index": sample["sclk_index"],
        "mclk_index": sample["mclk_index"],
    }
    if state is not None:
        row["state"] = state
    elif hasattr(bus, "state"):
        row["state"] = bus.state
    return row


def sample_series(bus, out_path, samples=1, interval=1.0, pair=1, clock=None):
    """Take `samples` readings and write a timestamped JSONL series to a new file.

    Refuses to overwrite an existing path (open mode 'x'); creates the parent directory if
    needed. Returns the number of samples written.
    """
    pair_offsets(pair)
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "x") as f:
        for i in range(samples):
            s = sample_once(bus, pair=pair)
            now = clock() if clock is not None else time.time()
            row = format_sample(bus, s, pair=pair, now=now)
            f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            if i + 1 < samples and interval:
                time.sleep(interval)
    return samples


def parse_series(path):
    """Read a sampler JSONL series back into a list of rows."""
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


class LiveBus:
    """The card's BAR5 behind the sampler's bus interface: index writes and data reads only."""

    def __init__(self, bar, pair):
        self.bar = bar
        self.index_reg, self.data_reg = pair_offsets(pair)

    def write(self, offset, value, _size):
        if offset != self.index_reg:
            raise PairRefused("a write to 0x%x is not this pair's index register" % offset)
        self.bar.wr(offset, value)

    def read(self, offset, _size):
        return self.bar.rd(offset)

    def clock_on(self):
        self.write(self.index_reg, SYSCON_CLOCK_CNTL_0, 4)
        word = self.read(self.data_reg, 4)
        return word != 0xFFFFFFFF and not word & 1


def main(argv=None, open_bar=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="evidence file to create (must not exist)")
    ap.add_argument("--pair", type=lambda s: int(s, 0), default=1,
                    help="BAR5 SMC pair 1, 2 or 3 (pair 0 is the driver's and is refused)")
    ap.add_argument("--words", default=None,
                    help="offline: comma-separated profile-index words to decode into the series")
    ap.add_argument("--live", action="store_true", help="read the card while a guest holds it")
    ap.add_argument("--samples", type=int, default=1, help="live: number of samples (gated)")
    ap.add_argument("--interval", type=float, default=1.0, help="live: seconds between samples")
    a = ap.parse_args(argv)

    try:
        pair_offsets(a.pair)
    except PairRefused as e:
        sys.stderr.write("refused: %s\n" % e)
        return 2

    if os.path.exists(a.out):
        sys.stderr.write("refused: output %s already exists; the sampler writes a new path only\n"
                         % a.out)
        return 1

    if a.words is not None:
        try:
            words = [parse_profile_word(w) for w in a.words.split(",") if w.strip()]
        except ValueError as e:
            sys.stderr.write("%s\n" % e)
            return 2
        parent = os.path.dirname(os.path.abspath(a.out))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        now = time.time()
        with open(a.out, "x") as f:
            for i, w in enumerate(words):
                s = decode_profile_index(w)
                s["pair"] = a.pair
                s["profile_index"] = PROFILE_INDEX
                row = format_sample(None, s, pair=a.pair, now=now + i, state="replay")
                f.write(json.dumps(row, sort_keys=True) + "\n")
        return 0

    if not a.live:
        sys.stderr.write("nothing to do: pass --words for the offline parser or --live for the card\n")
        return 3
    if open_bar is None:
        import hawaii_cfg_reset
        def open_bar():
            return hawaii_cfg_reset.Bar("/sys/bus/pci/devices/0000:02:00.0/resource5")
    bus = LiveBus(open_bar(), a.pair)
    if not bus.clock_on():
        sys.stderr.write("refused: the SMC clock is off, so an indirect read may fetch nothing\n")
        return 1
    sample_series(bus, a.out, samples=a.samples, interval=a.interval, pair=a.pair)
    return 0


if __name__ == "__main__":
    sys.exit(main())
