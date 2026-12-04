"""pc-trace-summary.py: the classes, the finding of a trace, and that no window is counted twice.

The executor model rests on these counts, so the reader of the model needs to know the counter is not
inventing them. The classes are the ranges this campaign measured, and the ranges are the claim, so the
boundary cases are asserted: a value just above the ROM band is firmware, a value in neither band is
`other` rather than a guess. The finder is asserted on the two shapes the tool actually writes, since a
window counted twice would inflate every total in the model. No card and no evidence file is needed.
"""
import importlib.util
import json
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("pc_trace_summary", RIG / "pc-trace-summary.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def sample(t, pc):
    return {"t_ms": t, "pc": "0x%08x" % pc}


def test_every_class_boundary_is_a_measured_value():
    assert mod.classify(0x00000000) == "zero"
    assert mod.classify(0x00000001) == "other", "one above a halt is not still a halt"
    assert mod.classify(0x00003178) == "rom"
    assert mod.classify(0x00003370) == "rom"
    assert mod.classify(0x00003fff) == "rom"
    assert mod.classify(0x00004000) == "other", "the gap between the ROM and the firmware stays a gap"
    assert mod.classify(0x00020000) == "firmware"
    assert mod.classify(0x00038210) == "firmware"
    assert mod.classify(0x00040000) == "other"


def test_values_between_the_bands_stay_other():
    for pc in (0x1fff, 0x00008000, 0x00ffff00):
        assert mod.classify(pc) == "other"


def test_both_report_shapes_are_found():
    """A traced reset report carries three windows; a stand-alone trace report carries one."""
    reset = {"trace_pre": {"samples": [sample(0, 0x20550)]},
             "trace_after_cfg": {"samples": [sample(0, 0x20550), sample(1, 0x0)]},
             "trace_after_halt": {"samples": [sample(0, 0x0)]}}
    solo = {"window_ms": 200, "trace": {"samples": [sample(0, 0x3180)]}}
    assert [p for p, _ in mod.find_traces(reset)] == ["report.trace_pre", "report.trace_after_cfg",
                                                      "report.trace_after_halt"]
    assert [p for p, _ in mod.find_traces(solo)] == ["report.trace"]
    assert mod.find_traces({"regs": [{"name": "SMC_PC_C", "value": "0x20550"}]}) == []


def test_a_report_dir_yields_each_window_once(tmp_path):
    row = tmp_path / "x9"
    row.mkdir()
    (row / "reset.json").write_text(json.dumps({
        "trace_pre": {"samples": [sample(0.0, 0x20550), sample(1.0, 0x23234)]},
        "trace_after_cfg": {"samples": [sample(250.0, 0x20550)]},
        "trace_after_halt": {"samples": [sample(0.0, 0x0)] * 3}}))
    (row / "start.json").write_text(json.dumps({"trace": {"samples": [sample(0.0, 0x3180)]}}))
    (row / "start.json.csv").write_text("t_ms,pc\n0.000,0x00003180\n")

    found = sorted((r, ph, len(s)) for r, ph, s, _ in mod.sources(tmp_path))
    assert found == [("x9", "start", 1), ("x9", "trace_after_cfg", 1), ("x9", "trace_after_halt", 3),
                     ("x9", "trace_pre", 2)], "the CSV mirror of a JSON window must not be counted again"


def test_the_summary_counts_classes_and_skips_zero_when_naming_a_range(tmp_path):
    samples = [{"t_ms": 0.0, "pc": 0x00003180}, {"t_ms": 1.0, "pc": 0x00003180},
               {"t_ms": 2.0, "pc": 0x00020550}, {"t_ms": 3.0, "pc": 0x0}]
    s = mod.summarise("x9", "trace_pre", samples, "x9/reset.json")
    assert (s["samples"], s["distinct_pcs"], s["zero"], s["rom"], s["firmware"], s["other"]) == \
        (4, 3, 1, 2, 1, 0)
    assert (s["low"], s["high"]) == ("0x00003180", "0x00020550")
    assert s["span_ms"] == "3.000"
    empty = mod.summarise("x9", "trace_pre", [], "x9/reset.json")
    assert (empty["low"], empty["high"], empty["span_ms"]) == ("", "", "")


@pytest.mark.parametrize("name", ["zero", "rom", "firmware"])
def test_every_class_cites_the_rows_that_measured_it(name):
    """A class boundary with no row behind it is an invented number, so it has to cite evidence."""
    _, cite = mod.RANGES[name]
    assert "(" in cite and ")" in cite, cite
    assert any(token in cite for token in ("X0", "X1", "X2", "X3", "X6", "X1n")), cite
