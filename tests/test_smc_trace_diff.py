"""The hardware and emulated SMC traces diffed (plan/0013#emulated-and-hardware-smc-traces-diffed).

smc-trace-diff.py normalizes a QEMU vfio_region_write trace (region 5, offsets 0x200..0x21c) and
an SMC model trace to one sequence of (pair, index, data-write) events and aligns them, reporting
the first divergence and the one-sided events. The hardware trace is write-only, so the model's
data reads are dropped; the output states that limit. On the recorded passing boot the normalized
hardware sequence is exactly the two index writes 0x80000004 then 0x80000370; the emulated start
path (the SMC-PC predicate's two reads on the model) aligns identically.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "smc-trace-diff.py"
TRACE = RIG / "work" / "runs" / "smc-trace-20261213-20261213T150031Z" / "vfio-trace.log"
TRACE_SHA = "72ca2505b8ce171df262059822591f4a075359aaa2ac9f3d5009205b3291e757"
sys.path.insert(0, str(RIG))
import smc_model  # noqa: E402


def run(hw_path, model_path, as_json=False):
    cmd = [sys.executable, str(TOOL), "--hardware", str(hw_path), "--model", str(model_path)]
    if as_json:
        cmd.append("--json")
    return subprocess.run(cmd, capture_output=True, text=True)


def hw_line(region_off, value, size=4):
    return "vfio_region_write  (0000:02:00.0:region5+0x%x, 0x%x, %d)\n" % (
        region_off, value, size)


def model_tsv(events):
    lines = ["kind\tpair\taddress\tvalue\tstate"]
    for kind, pair, addr, val in events:
        lines.append("%s\t%d\t0x%x\t0x%x\trunning" % (kind, pair, addr, val))
    return "\n".join(lines) + "\n"


def test_the_aligner_reports_first_divergence_and_one_sided_events(tmp_path):
    hw = tmp_path / "hw.log"
    hw.write_text(
        "vfio_region_write  (0000:02:00.0:region4+0x18, 0x0, 2)\n"      # other region: ignored
        + hw_line(0x200, 0x80000004)
        + hw_line(0x204, 0x1)
        + hw_line(0x200, 0x80000370)
        + hw_line(0x204, 0x20100))
    m = tmp_path / "model.tsv"
    m.write_text(model_tsv([
        ("index-write", 0, 0x80000004, 0x80000004),
        ("data-read", 0, 0x80000004, 0),          # invisible to the hardware trace
        ("data-write", 0, 0x80000004, 0x1),
        ("index-write", 0, 0x80000370, 0x80000370),
        ("data-read", 0, 0x80000370, 0x20100),    # invisible too
        ("data-write", 0, 0x80000370, 0x20101),   # differs from hardware 0x20100
    ]))
    r = run(hw, m, as_json=True)
    doc = json.loads(r.stdout)
    assert doc["hardware_events"] == 4 and doc["model_events"] == 4
    assert doc["matched_prefix"] == 3
    assert doc["identical"] is False
    d = doc["first_divergence"]
    assert d["position"] == 3
    assert "0x20100" in d["hardware"] and "0x20101" in d["model"]
    assert any("0x20100" in e for e in doc["hardware_only"])
    assert any("0x20101" in e for e in doc["model_only"])
    assert "write-only" in doc["note"] and "data reads are invisible" in doc["note"]
    text = run(hw, m)
    assert text.returncode == 1
    assert "note: the hardware trace is write-only" in text.stdout
    assert "first divergence at position 3" in text.stdout
    assert "hardware-only events: 1" in text.stdout and "model-only events: 1" in text.stdout


def test_the_normalized_events_use_pair_index_and_data_write():
    spec = __import__("importlib.util").util.spec_from_file_location("std", TOOL)
    std = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(std)
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
        f.write(hw_line(0x210, 0x80000004))   # pair 2 index
        f.write(hw_line(0x214, 0x5))          # pair 2 data
        f.write(hw_line(0x21C, 0x9))          # pair 3 data, no index yet -> index 0
        p = f.name
    try:
        ev = std.normalize_hardware(p)
    finally:
        os.unlink(p)
    assert ev == [("index", 2, 0x80000004), ("data-write", 2, 0x80000004, 0x5),
                  ("data-write", 3, 0, 0x9)]


def test_recorded_hardware_trace_is_the_two_index_writes(tmp_path):
    if not TRACE.is_file():
        pytest.skip("the recorded SMC access trace is absent (work/runs/smc-trace-20261213-"
                    "20261213T150031Z); run evidence is not committed")
    assert hashlib.sha256(TRACE.read_bytes()).hexdigest() == TRACE_SHA
    # the emulated start path: the SMC-PC predicate's two reads on the model
    m = smc_model.SMCModel(state="running")
    m.write(0x200, 0x80000004, 4)
    m.read(0x204, 4)
    m.write(0x200, 0x80000370, 4)
    m.read(0x204, 4)
    model = tmp_path / "model.tsv"
    model.write_text(m.trace_tsv())
    r = run(TRACE, model)
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert "hardware events: 2  model events: 2  matched prefix: 2" in out
    assert "alignment: identical after normalization" in out
    assert "note: the hardware trace is write-only; data reads are invisible to it" in out
    # the model carried two data reads; they are dropped from the alignment
    assert m.trace_tsv().count("data-read") == 2
    doc = json.loads(run(TRACE, model, as_json=True).stdout)
    assert doc["hardware_events"] == 2 and doc["identical"] is True
