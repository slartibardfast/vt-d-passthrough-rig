"""The read-only clock sampler, offline (plan/0013#the-clock-sampler).

clock_sampler.py reads the current clocks and DPM level through SMC
TARGET_AND_CURRENT_PROFILE_INDEX (0xC0200014, cikd.h:115) over a BAR5 index/data pair the
driver does not use. The register-access census (work/rea/smc-pair-sites.tsv) has all 99
driver sites on pair 0 (0x200/0x204), so the sampler refuses pair 0 and defaults to pair 1
(0x208/0x20C). It writes only its own pair's index register and never a data port. The tests
drive it against smc_model.SMCModel; the live half against a fake BAR that logs every write.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "clock_sampler.py"
sys.path.insert(0, str(RIG))
import clock_sampler  # noqa: E402
import smc_model  # noqa: E402


def profile_word(level=0, mclk_index=0, sclk_index=0):
    return ((level & 0xF) << 4) | ((mclk_index & 0xF) << 8) | ((sclk_index & 0x1F) << 16)


def test_pair_selection_refuses_the_driver_pair_and_names_the_offsets():
    with pytest.raises(clock_sampler.PairRefused) as e:
        clock_sampler.pair_offsets(0)
    assert "0x200" in str(e.value) and "0x204" in str(e.value)
    assert clock_sampler.pair_offsets(1) == (0x208, 0x20C)
    assert clock_sampler.pair_offsets(2) == (0x210, 0x214)
    assert clock_sampler.pair_offsets(3) == (0x218, 0x21C)
    with pytest.raises(clock_sampler.PairRefused):
        clock_sampler.pair_offsets(4)
    with pytest.raises(clock_sampler.PairRefused):
        clock_sampler.pair_offsets(-1)


def test_decode_profile_index_reads_level_sclk_and_mclk_indices():
    raw = profile_word(level=1, mclk_index=2, sclk_index=3)
    assert raw == 0x30210
    d = clock_sampler.decode_profile_index(raw)
    assert d == {"raw": 0x30210, "dpm_level": 1, "sclk_index": 3, "mclk_index": 2}
    # the field masks are cikd.h/smu_7_0_1_sh_mask.h: mask 0x1f0000, 0xf00, 0xf0
    assert d["dpm_level"] == (raw >> 4) & 0xF
    assert d["mclk_index"] == (raw >> 8) & 0xF
    assert d["sclk_index"] == (raw >> 16) & 0x1F


def test_parse_profile_word_accepts_hex_and_decimal():
    assert clock_sampler.parse_profile_word("0x30210") == 0x30210
    assert clock_sampler.parse_profile_word("197136") == 0x30210
    assert clock_sampler.parse_profile_word(0x30210) == 0x30210
    with pytest.raises(ValueError):
        clock_sampler.parse_profile_word("not-a-word")


def test_sample_writes_only_its_pair_index_register_and_never_a_data_port():
    m = smc_model.SMCModel(state="running")
    m.set_dpm_profile(level=1, sclk_index=3, mclk_index=2)
    m.trace.clear()
    writes = []
    real_write = m.write

    def recording_write(offset, value, size):
        writes.append((offset, value))
        return real_write(offset, value, size)

    m.write = recording_write
    s = clock_sampler.sample_once(m, pair=1)
    # exactly one write: the index register of pair 1 (0x208) with the profile index
    assert writes == [(0x208, 0xC0200014)]
    assert all(off != 0x204 and off != 0x20C for off, _ in writes)
    assert m.writes == []
    assert s["pair"] == 1
    assert s["profile_index"] == 0xC0200014
    assert s["raw"] == 0x30210
    assert s["dpm_level"] == 1
    assert s["sclk_index"] == 3
    assert s["mclk_index"] == 2
    # the model logged a data read on pair 1 and no data write anywhere
    kinds = [(t["kind"], t["pair"], t["address"]) for t in m.trace]
    assert ("index-write", 1, 0xC0200014) in kinds
    assert any(k == "data-read" and p == 1 and a == 0xC0200014 for k, p, a in kinds)
    assert not any(k == "data-write" for k, _p, _a in kinds)


def test_refused_pair_writes_nothing_to_the_model():
    m = smc_model.SMCModel(state="running")
    m.trace.clear()
    writes = []
    real_write = m.write
    m.write = lambda offset, value, size: (writes.append(offset), real_write(offset, value, size))
    with pytest.raises(clock_sampler.PairRefused):
        clock_sampler.sample_once(m, pair=0)
    assert writes == []
    assert m.trace == []


def test_series_is_timestamped_jsonl_at_a_new_path_and_never_overwrites(tmp_path):
    m = smc_model.SMCModel(state="running")
    m.set_dpm_profile(level=0, sclk_index=1, mclk_index=2)
    out = tmp_path / "evidence" / "clocks.jsonl"
    out.parent.mkdir()
    stamps = iter([1000.0, 1001.5])

    n = clock_sampler.sample_series(m, str(out), samples=2, interval=0.0, pair=1,
                                    clock=lambda: next(stamps))
    assert n == 2
    lines = [json.loads(l) for l in out.read_text().splitlines()]
    assert len(lines) == 2
    for i, row in enumerate(lines):
        assert row["timestamp"].endswith("Z")
        assert row["pair"] == 1
        assert row["dpm_level"] == 0
        assert row["sclk_index"] == 1
        assert row["mclk_index"] == 2
    assert lines[0]["epoch"] == 1000.0
    assert lines[1]["epoch"] == 1001.5
    # the parser reads the series back
    assert clock_sampler.parse_series(str(out)) == lines
    # an existing output file is refused; its bytes are unchanged
    before = out.read_bytes()
    with pytest.raises(FileExistsError):
        clock_sampler.sample_series(m, str(out), samples=1, interval=0.0, pair=1)
    assert out.read_bytes() == before


def test_series_against_the_model_states_the_smc_exposes():
    m = smc_model.SMCModel(state="halted")
    m.set_dpm_profile(level=1, sclk_index=5, mclk_index=4)
    s = clock_sampler.sample_once(m, pair=2)
    assert s["dpm_level"] == 1 and s["sclk_index"] == 5 and s["mclk_index"] == 4
    row = clock_sampler.format_sample(m, s, pair=2, now=1000.0)
    assert row["state"] == "halted"
    assert row["address"] == 0xC0200014


def test_cli_refuses_the_driver_pair_before_creating_an_output(tmp_path):
    out = tmp_path / "clocks.jsonl"
    p = subprocess.run([sys.executable, str(TOOL), "--pair", "0", "--out", str(out),
                        "--words", "0x30210"],
                       capture_output=True, text=True)
    assert p.returncode == 2, p.stdout + p.stderr
    assert "0x200" in p.stderr
    assert not out.exists()


def test_cli_offline_replay_parses_words_to_a_new_series(tmp_path):
    out = tmp_path / "clocks.jsonl"
    p = subprocess.run([sys.executable, str(TOOL), "--pair", "1", "--out", str(out),
                        "--words", "0x30210,0x10000"],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    rows = [json.loads(l) for l in out.read_text().splitlines()]
    assert len(rows) == 2
    assert rows[0]["raw"] == 0x30210 and rows[0]["sclk_index"] == 3
    assert rows[1]["dpm_level"] == 0 and rows[1]["mclk_index"] == 0
    assert all(r["pair"] == 1 for r in rows)


class FakeBar:
    """Pair 1 of a card: indirect registers behind an index, and a log of every write."""

    def __init__(self, regs):
        self.regs, self.index, self.writes = regs, None, []

    def wr(self, offset, value):
        self.writes.append(offset)
        self.index = value

    def rd(self, offset):
        assert offset == 0x20C
        return self.regs[self.index]


def test_the_live_half_writes_only_its_index_register(tmp_path):
    bar = FakeBar({0x80000004: 0x01000000, 0xC0200014: 0x30210})
    out = tmp_path / "live.jsonl"
    code = clock_sampler.main(["--out", str(out), "--live", "--samples", "3", "--interval", "0"],
                              open_bar=lambda: bar)
    assert code == 0 and set(bar.writes) == {0x208}
    assert [r["dpm_level"] for r in clock_sampler.parse_series(str(out))] == [1, 1, 1]


def test_the_live_half_refuses_a_stopped_clock_and_a_dead_path(tmp_path):
    for word in (0x00000001, 0xFFFFFFFF):
        out = tmp_path / "live.jsonl"
        code = clock_sampler.main(["--out", str(out), "--live"],
                                  open_bar=lambda: FakeBar({0x80000004: word}))
        assert code == 1 and not out.exists()
