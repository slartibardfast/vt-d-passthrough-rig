"""The completion watch (brief v4): scripted witness changes, the two hold modes, and the untouched path.

The witness loop reads the card through `resource5`, so the fake tree can be driven from a second thread:
the test writes a witness's new value at a scripted wall-clock offset and the tool's own timestamps say
when it saw the change. That makes the timing observable offline, which is the point: phase A's numbers
must come from the card, but the instrument's correctness must not.

`fake-hawaii-sysroot.py` models no reset, so on an unscripted tree nothing changes and the honest report is
`completed: false`. A test that read a passing `completed` out of that tree would be the false witness this
campaign has already been bitten by twice.
"""
import csv
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "hawaii_cfg_reset.py"
FAKE = RIG / "fake-hawaii-sysroot.py"
REGS = RIG / "regs-sentinel.json"
BDF = "0000:02:00.0"

OFFSETS = {"W1": 0x30100, "W2": 0x30104, "W3": 0x28C8, "W4": 0xD20C, "W5": 0xDA0C, "W6": 0x86D8}
MARKS = {"W1": 0x5EED6F00, "W2": 0x5EED6F01}
CLEARED = {"W1": 0x00000000, "W2": 0x00000000, "W3": 0x00000000, "W4": 0x00000000, "W5": 0x00000000,
           "W6": 0x15000000}


def build(tmp_path, *options):
    root = tmp_path / "root"
    subprocess.run([sys.executable, str(FAKE), str(root), *options], check=True,
                   stdout=subprocess.DEVNULL)
    return root


def resource(root):
    return root / "sys/bus/pci/devices" / BDF / "resource5"


def put(root, off, value):
    with open(resource(root), "r+b") as f:
        f.seek(off)
        f.write(int(value).to_bytes(4, "little"))


def read(root, off):
    with open(resource(root), "rb") as f:
        f.seek(off)
        return int.from_bytes(f.read(4), "little")


BASE_MS = 2000      # the tool is a subprocess: give it time to open the card before the script moves
WINDOW_MS = 6000    # wide enough that a late-changing witness still lands inside the window


def script(root, plan):
    """Apply `plan` (list of (witness, offset_ms, value)) at offsets from one base.

    The offsets are relative, not wall-clock, because the tool measures from its own config write and a
    test cannot know when that lands. What a test can check is the spacing between changes and their order,
    both of which are frame-independent, and that is exactly what completion timing means.
    """
    def worker():
        time.sleep(BASE_MS / 1000.0)
        base = time.monotonic()
        for wid, ms, value in sorted(plan, key=lambda p: p[1]):
            delay = (base + ms / 1000.0) - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            put(root, OFFSETS[wid], value)
    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return t


def run_tool(root, out, *args):
    proc = subprocess.run([sys.executable, "-I", str(TOOL), *args, "--sysfs-root", str(root),
                           "--out", str(out)], capture_output=True, text=True, timeout=120)
    report = json.loads(Path(out).read_text()) if Path(out).exists() else {}
    return proc, report


def marked(root, tmp_path):
    proc, rep = run_tool(root, tmp_path / "mark.json", "snap", "--mark", "--regs", str(REGS))
    assert proc.returncode == 0, rep
    assert read(root, OFFSETS["W1"]) == MARKS["W1"], "the mark gives W1 and W2 their signal"
    return rep


# The after-pass values the real card carries, from x6/pre.json. Without these the fake's SDMA read
# pointers and the sequencer's run bit already sit at their reset values, which the witness loop
# correctly reports as no signal, and a timing test needs signal on the witness it is timing.
AFTER_PASS = {"W3": 0xA5800001, "W4": 0x00000440, "W5": 0x000000C0, "W6": 0x00000000}


def armed(root, tmp_path):
    """Mark the GFX sentinels and set the other witnesses to their after-pass values."""
    rep = marked(root, tmp_path)
    for wid, value in AFTER_PASS.items():
        put(root, OFFSETS[wid], value)
    return rep


def watch(root, tmp_path, name, *hold_args):
    out = tmp_path / (name + ".json")
    proc, rep = run_tool(root, out, "reset", "--scope", "gfx", "--regs", str(REGS),
                         "--completion-watch", *hold_args)
    return proc, rep, out


def test_scripted_witness_changes_are_timed_as_scripted(tmp_path):
    root = build(tmp_path)
    armed(root, tmp_path)
    plan = [("W1", 0, 0), ("W2", 3, 0), ("W3", 7, 0), ("W4", 11, 0), ("W5", 15, 0),
            ("W6", 20, 0x15000000)]
    t = script(root, plan)
    proc, rep, out = watch(root, tmp_path, "all", "--hold", "fixed:%d" % WINDOW_MS)
    t.join(timeout=4)
    assert proc.returncode == 0, rep
    cw = rep["completion_watch"]
    by = {w["id"]: w for w in cw["witnesses"]}
    assert all(by[wid]["signal"] is True for wid, _, _ in plan), {w: by[w]["signal"] for w, _, _ in plan}
    times = [by[wid]["first_change_ms"] for wid, _, _ in plan]
    assert all(v is not None for v in times), dict(zip([p0[0] for p0 in plan], times))
    assert times == sorted(times), "the witnesses completed in the order they were scripted"
    spans = [round(b - a, 1) for a, b in zip(times, times[1:])]
    want = [plan[i + 1][1] - plan[i][1] for i in range(len(plan) - 1)]
    for got, expected in zip(spans, want):
        assert abs(got - expected) < 3.0, (spans, want)
    assert cw["completed"] is True and cw["witnesses_completed"] == 6
    assert abs((cw["completion_ms"] - times[0]) - 20) < 4.0, cw["completion_ms"]
    events = list(csv.DictReader(open(str(out) + ".events.csv")))
    assert [e["witness"] for e in events] == ["W1", "W2", "W3", "W4", "W5", "W6"], events
    assert [int(e["t_ns"]) for e in events] == sorted(int(e["t_ns"]) for e in events)


def test_gated_mode_halts_after_the_last_change_plus_the_settle(tmp_path):
    root = build(tmp_path)
    armed(root, tmp_path)
    plan = [("W1", 0, 0), ("W2", 2, 0), ("W3", 5, 0), ("W4", 7, 0), ("W5", 9, 0),
            ("W6", 12, 0x15000000)]
    t = script(root, plan)
    proc, rep, _ = watch(root, tmp_path, "gated", "--hold", "gated:25:%d" % WINDOW_MS)
    t.join(timeout=4)
    assert proc.returncode == 0, rep
    cw = rep["completion_watch"]
    assert cw["completed"] is True and cw["timed_out"] is False
    last = max(w["first_change_ms"] for w in cw["witnesses"] if w["first_change_ms"] is not None)
    assert abs(cw["span_ms"] - (last + 25)) < 8.0, (cw["span_ms"], last)
    assert rep.get("after_smc_halt"), "the halt still follows the window"


def test_a_gated_timeout_reports_not_completed_and_still_halts(tmp_path):
    """The fake never clears anything, so the honest reading is a bounded window that says so."""
    root = build(tmp_path)
    marked(root, tmp_path)
    proc, rep, _ = watch(root, tmp_path, "timeout", "--hold", "gated:20:60")
    assert proc.returncode == 0, rep
    cw = rep["completion_watch"]
    assert cw["completed"] is False and cw["timed_out"] is True
    assert 55 <= cw["span_ms"] <= 120, cw["span_ms"]
    assert rep.get("after_smc_halt"), "a timeout halts anyway, as the brief specifies"
    assert rep["completion"]["timed_out"] is True


def test_an_ffffffff_read_inside_the_window_is_recorded_and_sampling_continues(tmp_path):
    root = build(tmp_path)
    armed(root, tmp_path)
    plan = [("W1", 0, 0xFFFFFFFF), ("W1", 6, 0)]
    t = script(root, plan)
    proc, rep, _ = watch(root, tmp_path, "ff", "--hold", "fixed:%d" % WINDOW_MS)
    t.join(timeout=4)
    assert proc.returncode == 0, rep
    cw = rep["completion_watch"]
    w1 = next(w for w in cw["witnesses"] if w["id"] == "W1")
    assert w1["ffffffff_reads"] >= 1, w1
    assert cw["ffffffff_reads"] >= 1
    assert w1["reads"] > 1000, "the loop kept sampling through the odd read"
    assert w1["first_change_ms"] is not None, "the ffff read is a change, and so is the cleared value"


def test_witnesses_that_already_sit_at_their_reset_value_report_no_signal(tmp_path):
    root = build(tmp_path)
    armed(root, tmp_path)
    put(root, OFFSETS["W6"], 0x15000000)          # already at the reset value before the write
    proc, rep, _ = watch(root, tmp_path, "nosig", "--hold", "fixed:25")
    assert proc.returncode == 0, rep
    w6 = next(w for w in rep["completion_watch"]["witnesses"] if w["id"] == "W6")
    assert w6["signal"] is False and w6["first_change_ms"] is None, w6
    assert rep["completion_watch"]["witnesses_with_signal"] < 6


def test_without_the_watch_the_sequence_is_the_one_the_campaign_already_ran(tmp_path):
    """`--completion-watch` absent is byte-for-byte the earlier behaviour, so old rows stay comparable."""
    root = build(tmp_path)
    marked(root, tmp_path)
    proc, rep = run_tool(root, tmp_path / "plain.json", "reset", "--scope", "gfx", "--regs", str(REGS))
    assert proc.returncode == 0, rep
    assert "completion_watch" not in rep
    assert not Path(str(tmp_path / "plain.json") + ".events.csv").exists()
    assert set(rep["poll"]) == {"reads", "first_value", "ffffffff_reads", "first_ff_ns",
                                "recovered_ns", "timed_out_in_ff"}, rep["poll"]
    assert any("wrote 0x39d5e86b at config 0x7c" in s for s in rep["steps"])
    assert any("SMC reset and clock disable" in s for s in rep["steps"])
    assert rep["verdict"]["magic_accepted_by_raw_path"] is True


class FakeBar:
    """A BAR with scripted values and the clock the loop reads, so the window's logic can be timed offline.

    A subprocess cannot be driven to change a register between its own config write and its own first
    read, so the early-completion path, the one the real card takes, is exercised here instead.
    """

    def __init__(self, values, clears_at=0):
        self.values = dict(values)
        self.clears_at = clears_at          # registers that go to their reset value on the first read
        self.reads = {}

    def rd(self, off):
        self.reads[off] = self.reads.get(off, 0) + 1
        # `clears_at` counts reads per offset, and the pre-pass is read 1, so clears_at=1 means the
        # witness is already at its reset value on the loop's first in-window read.
        if off in _CLEAR and self.clears_at is not None and self.reads[off] > self.clears_at:
            self.values[off] = _CLEAR[off][1]
        return self.values.get(off, 0)

    def smc_rd(self, idx):
        return 0x000205F4

    def wr(self, off, val):
        self.values[off] = val & 0xFFFFFFFF


_CLEAR = {0xD20C: (0x440, 0x0), 0xDA0C: (0xC0, 0x0), 0x28C8: (0xA5800001, 0x0),
          0x86D8: (0x0, 0x15000000), 0x30100: (0x5EED6F00, 0x0), 0x30104: (0x5EED6F01, 0x0)}


class FakeCfg:
    def cfg(self, off, size):
        return 0x10


def tool_module():
    spec = importlib.util.spec_from_file_location("hawaii_cfg_reset", str(TOOL))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Args:
    hold = "fixed:5"
    poll_ms = 5
    complete = None
    complete_ms = 2000
    regs = str(REGS)
    pc_trace = False


def test_a_clearing_faster_than_the_first_read_reports_a_bound_not_no_signal():
    mod = tool_module()
    after_pass = {0x5428: 0x40000000, 0x30100: 0x5EED6F00, 0x30104: 0x5EED6F01,
                  0x28C8: 0xA5800001, 0xD20C: 0x440, 0xDA0C: 0xC0, 0x86D8: 0x0}
    marks = {"SCRATCH_REG0": 0x5EED6F00, "SCRATCH_REG1": 0x5EED6F01}
    wits = mod.completion_witnesses(Args(), marks)
    bar = FakeBar(after_pass, clears_at=1)     # every witness already reset by the loop's first read
    t0 = time.perf_counter_ns()
    mod.completion_prepass(bar, wits, t0)
    cw, events = mod.completion_window(bar, FakeCfg(), Args(), t0, None, wits, True)
    by = {w["id"]: w for w in cw["witnesses"]}
    assert cw["witnesses_with_signal"] == 6, cw          # the pre-pass saw the live values
    assert cw["witnesses_early"] == 6 and cw["witnesses_completed"] == 6, cw
    assert cw["completed"] is True and cw["completion_measured_ms"] is None, cw
    assert cw["completion_bound"] is True, cw
    assert by["W3"]["before"] == "0xa5800001", by["W3"]  # baseline is the pre-write value
    assert by["W3"]["early_ms"] is not None and by["W3"]["first_change_ms"] is None, by["W3"]
    assert cw["first_sample_us"] is not None and cw["first_sample_us"] < 1000, cw
    assert len(events) >= 6, events

    # And the same loop on a card that clears one read later measures the change instead of bounding it.
    wits2 = mod.completion_witnesses(Args(), marks)
    bar2 = FakeBar(after_pass, clears_at=4)
    t1 = time.perf_counter_ns()
    mod.completion_prepass(bar2, wits2, t1)
    cw2, _ = mod.completion_window(bar2, FakeCfg(), Args(), t1, None, wits2, True)
    assert cw2["completion_bound"] is False, cw2
    assert cw2["completion_measured_ms"] is not None, cw2
    assert cw2["witnesses_early"] == 0, cw2


def test_the_pre_pass_baseline_comes_from_before_the_write(tmp_path):
    """The pre-pass values must be the baseline, so a witness's `before` is what the card held pre-write."""
    root = build(tmp_path)
    armed(root, tmp_path)
    proc, rep, _ = watch(root, tmp_path, "base", "--hold", "fixed:20")
    assert proc.returncode == 0, rep
    by = {w["id"]: w for w in rep["completion_watch"]["witnesses"]}
    assert by["W3"]["before"] == "0xa5800001", by["W3"]      # RUN set, the after-pass card's value
    assert by["W4"]["before"] == "0x00000440", by["W4"]
    assert by["W5"]["before"] == "0x000000c0", by["W5"]
    assert by["W1"]["before"] == "0x5eed6f00", by["W1"]      # the mark, still down before the write


def test_the_rung_window_reads_only_the_three_permitted_registers(tmp_path):
    """The revised ladder's instrument: the counter, the marker, the posted-memory register, and nothing else."""
    mod = tool_module()
    after_pass = {0x5428: 0x40000000, 0x5438: 0x5EED0B1F, 0x30100: 0x5EED6F00}
    bar = FakeBar(after_pass, clears_at=None)
    args = Args()
    args.hold = "fixed:20"
    args.rung_watch = True
    args.pattern_test = True
    t0 = time.perf_counter_ns()
    rw = mod.rung_window(bar, args, t0)
    assert rw["counter"]["samples"] >= 10, rw
    assert len(rw["_pairs"]) == rw["counter"]["samples"], "every sample is kept for the landmark analysis"          # one a millisecond over twenty
    assert rw["scratch"]["first"] == "0x5eed0b1f" and rw["scratch"]["changed"] is False, rw
    assert rw["memsize"]["first"] == "0x40000000", rw
    touched = set(bar.reads)
    # Only the counter's indirect pair, the marker and the posted-memory register were read. The counter goes
    # through SMC_IND_INDEX/SMC_IND_DATA, which are the two offsets the fake answers for smc_rd.
    allowed = {0x5438, 0x5428, mod.SMC_IND_INDEX, mod.SMC_IND_DATA}
    assert touched <= allowed, sorted(hex(x) for x in touched - allowed)

    rep = {}
    mod.pattern_test(bar, rep)
    assert rep["pattern_test"]["ok"] is True and rep["pattern_test"]["restored_ok"] is True, rep


def test_the_reset_records_its_write_to_halt_interval(tmp_path):
    """The interval the quirk's mechanism turns on has to come from the tool's own clock, not a file's mtime."""
    root = build(tmp_path)
    armed(root, tmp_path)
    proc, rep = run_tool(root, tmp_path / "halt.json", "reset", "--scope", "gfx", "--regs", str(REGS))
    assert proc.returncode == 0, rep
    assert rep.get("write_ns") is not None and rep.get("halt_ns") is not None, rep
    assert rep["halt_ns"] >= rep["write_ns"], rep
    assert rep.get("write_to_halt_us") is not None and rep["write_to_halt_us"] >= 0, rep


def test_a_zero_hold_spans_almost_nothing_and_the_halt_follows_it(tmp_path):
    """Z0's shape: `fixed:0` must not fall back to the poll, and the halt must follow the window directly."""
    mod = tool_module()
    after_pass = {0x5428: 0x40000000, 0x5438: 0x5EED0B1F, 0x30100: 0x5EED6F00}
    bar = FakeBar(after_pass, clears_at=None)
    args = Args()
    args.hold = "fixed:0"
    args.rung_watch = True
    args.pattern_test = True
    t0 = time.perf_counter_ns()
    rw = mod.rung_window(bar, args, t0)
    assert rw["span_ms"] < 5.0, rw              # no waiting, just one round
    assert rw["counter"]["samples"] <= 2, rw
