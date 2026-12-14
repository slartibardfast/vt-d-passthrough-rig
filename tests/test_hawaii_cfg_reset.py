"""hawaii_cfg_reset.py on a fake sysfs tree: every mode's write sequence, and every refusal.

This is the dry-run the reset-depth runbook asks for before any mode meets the card
(plan/0011). The tree comes from fake-hawaii-sysroot.py, so the runs go through the
tool's own --sysfs-root switch. Order-sensitive cases run the tool in-process with
every MMIO write and config write logged, because a soft-reset pulse leaves the file
as it found it and only the log shows it happened.
"""
import importlib.util
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "hawaii_cfg_reset.py"
FAKE = RIG / "fake-hawaii-sysroot.py"
REGS = RIG / "regs-hawaii.json"
BDF = "0000:02:00.0"
MAGIC = 0x39D5E86B
GRBM_BITS = 0x000F0005     # CP, RLC, GFX, CPF, CPC, CPG
SRBM_BITS = 0x00100040     # DMA, DMA1


def dev_path(root):
    return root / "sys/bus/pci/devices" / BDF


def build(tmp_path, *options):
    root = tmp_path / "root"
    subprocess.run([sys.executable, str(FAKE), str(root), *options], check=True,
                   stdout=subprocess.DEVNULL)
    return root


def tool(root, out, *args):
    """Run the tool as the runbook does (python3 -I) and return (exit code, report)."""
    proc = subprocess.run([sys.executable, "-I", str(TOOL), *args,
                           "--sysfs-root", str(root), "--out", str(out)],
                          capture_output=True, text=True)
    return proc.returncode, json.loads(Path(out).read_text())


def dword(path, off):
    return struct.unpack_from("<I", Path(path).read_bytes(), off)[0]


def put(path, off, val):
    data = bytearray(Path(path).read_bytes())
    struct.pack_into("<I", data, off, val)
    Path(path).write_bytes(bytes(data))


def assert_command_restored(config):
    """The tool leaves COMMAND as it found it: 0x0142 in the fake tree, memory decode on."""
    assert struct.unpack_from("<H", config.read_bytes(), 4)[0] == 0x0142


class FakeTime:
    """The tool's clock, made instant: sleeps are recorded and monotonic advances
    a second a call, so a five-second wait is five reads."""

    def __init__(self):
        self.slept = []
        self._mono = 0.0
        self._ns = 0

    def monotonic(self):
        self._mono += 1
        return self._mono

    def perf_counter_ns(self):
        self._ns += 1_000_000
        return self._ns

    def sleep(self, seconds):
        self.slept.append(seconds)

    def time_ns(self):
        """The wall clock, tied to the same fake nanosecond counter so a trace's
        stamps are deterministic."""
        return 1_700_000_000_000_000_000 + self._ns

    def strftime(self, *a):
        return time.strftime(*a)

    def gmtime(self, *a):
        return time.gmtime(*a)


def load_tool():
    spec = importlib.util.spec_from_file_location("hcr", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inprocess(hcr, monkeypatch, capsys, root, argv):
    """Run main() in-process with every write logged in order:
    ("mmio", offset, value) and ("config", offset, value)."""
    log = []
    orig_wr, orig_cfg_write = hcr.Bar.wr, hcr.Dev.cfg_write

    def wr(bar_self, off, val):
        log.append(("mmio", off, val & 0xFFFFFFFF))
        orig_wr(bar_self, off, val)

    def cfg_write(dev_self, off, size, val):
        log.append(("config", off, val))
        return orig_cfg_write(dev_self, off, size, val)

    clock = FakeTime()
    monkeypatch.setattr(hcr.Bar, "wr", wr)
    monkeypatch.setattr(hcr.Dev, "cfg_write", cfg_write)
    monkeypatch.setattr(hcr, "time", clock)
    monkeypatch.setattr(sys, "argv", [str(TOOL), *argv, "--sysfs-root", str(root)])
    with pytest.raises(SystemExit) as caught:
        hcr.main()
    report = json.loads(capsys.readouterr().out)
    return caught.value.code, report, log, clock


def magic_index(log):
    return [i for i, entry in enumerate(log) if entry == ("config", 0x7C, MAGIC)]


def mmio_writes(log):
    return [(off, val) for kind, off, val in log if kind == "mmio"]


# ---------------------------------------------------------------- the regs file

def test_the_regs_file_is_complete_and_inside_bar5():
    hcr = load_tool()
    regs = hcr.load_regs(str(REGS))
    names = {r["name"] for r in regs}
    raw = json.loads(REGS.read_text())["regs"]
    assert len(raw) == 70 and len(regs) == 70                    # 22 carried, 48 added by v2.5
    for r in raw:
        assert r["tier"] in (1, 2), r                             # no entry reads without a tier
        assert r.get("src"), r                                    # and none without a citation
        assert sum(k in r for k in ("off", "smc", "pcie")) == 1, r
    for r in regs:
        if "off" in r:
            assert r["off"] % 4 == 0 and r["off"] < 0x40000, r
    assert {"SCRATCH_REG0", "SCRATCH_REG1", "BIF_SCRATCH0", "BIF_SCRATCH1"} <= names
    assert {"SMC_SYSCON_RESET_CNTL", "SMC_IND_ACCESS_CNTL", "RCU_MISC_CTRL", "CC_RCU_FUSES",
            "RCU_UC_EVENTS", "FIRMWARE_FLAGS", "BIOS_SCRATCH_0", "BIOS_SCRATCH_6",
            "SDMA1_GFX_RB_WPTR", "CONFIG_CNTL"} <= names
    assert {"BIF_RESET_EN", "BX_RESET_EN", "MC_SHARED_BLACKOUT_CNTL", "PCIE_STRAP_PI",
            "SRBM_STATUS2", "CP_RB0_RPTR"} <= {r["name"] for r in regs if r["tier"] == 2}
    domains = {r["domain"] for r in regs}
    assert {"gfx", "sdma", "smc", "mc", "ih", "display", "srbm", "bios_scratch", "bif",
            "pcie"} <= domains


def test_an_untiered_regs_entry_is_refused(tmp_path):
    root = build(tmp_path)
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"regs": [{"name": "X", "domain": "gfx", "off": "0x100"}]}))
    code, report = tool(root, tmp_path / "o.json", "snap", "--regs", str(broken))
    assert code == 2 and "declares no tier" in report["refused"]


def test_snap_refuses_a_regs_file_with_a_todo(tmp_path):
    root = build(tmp_path)
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"regs": [{"name": "X", "domain": "gfx", "tier": 1,
                                            "off": "TODO"}]}))
    code, report = tool(root, tmp_path / "o.json", "snap", "--regs", str(broken))
    assert code == 2 and "no byte offset yet" in report["refused"]


# ---------------------------------------------------------------- probe

def test_probe_reads_a_live_card_and_touches_only_the_smc_index(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    before = res.read_bytes()
    code, report = tool(root, tmp_path / "o.json", "probe")
    assert code == 0
    assert report["mmio_live"] is True and report["smc_running"] is True
    assert report["fusestrap_px_capable"] is False and report["config_id_after"] == "1002:67b0"
    assert report["driver"] == "vfio-pci" and report["reset_method"] == "bus"
    changed = [i for i in range(0, len(before), 4) if before[i:i + 4] != res.read_bytes()[i:i + 4]]
    assert changed == [0x200]           # the SMC index register, left at the last index read
    assert_command_restored(dev_path(root) / "config")


def test_probe_skips_smc_reads_on_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    res = dev_path(root) / "resource5"
    code, report = tool(root, tmp_path / "o.json", "probe")
    assert code == 0 and report["mmio_live"] is False
    assert "smc_running" not in report and "skipped" in report["note"]
    assert set(res.read_bytes()) == {0xFF}
    assert_command_restored(dev_path(root) / "config")


# ---------------------------------------------------------------- the envelope's refusals

def test_card_gone_is_exit_3_and_writes_nothing(tmp_path):
    root = build(tmp_path, "--card-gone")
    config = dev_path(root) / "config"
    pristine = config.read_bytes()
    code, report = tool(root, tmp_path / "o.json", "probe")
    assert code == 3 and report["STOP"]
    assert config.read_bytes() == pristine


def test_an_open_vfio_device_refuses(tmp_path):
    root = build(tmp_path, "--holder", "4242")
    config = dev_path(root) / "config"
    pristine = config.read_bytes()
    code, report = tool(root, tmp_path / "o.json", "reset")
    assert code == 2 and "4242" in report["refused"]
    assert config.read_bytes() == pristine


# ---------------------------------------------------------------- the two liveness witnesses

def test_a_posted_card_records_both_witnesses_agreeing(tmp_path):
    root = build(tmp_path)
    code, report = tool(root, tmp_path / "o.json", "probe")
    assert code == 0
    assert report["bif_reset_en"] == "0xabc906d8"
    assert report["config_memsize"] == "0x40000000"
    assert report["mmio_live"] is True and report["posted"] is True
    assert report["posted_agrees"] is True
    # the fake now carries the recorded after-pass scratch read (bit 9 set, so the
    # amdgpu CIK predicate also reads posted): both witnesses agree
    assert report["bios_scratch_7"] == "0x00030300" and report["asic_init_complete"] is True


def test_an_unposted_card_passes_every_gate_with_posted_false(tmp_path):
    """The gate is BIF path liveness, so a card that never posted stays workable:
    that is the state the executor trials ask about (H2)."""
    root = build(tmp_path, "--unposted")
    code, report = tool(root, tmp_path / "probe.json", "probe")
    assert code == 0
    assert report["bif_reset_en"] == "0xabc906d8" and report["config_memsize"] == "0x00000000"
    assert report["mmio_live"] is True and report["posted"] is False
    assert report["posted_agrees"] is False
    for argv in (["softreset"], ["snap", "--regs", str(REGS)], ["smc-halt"]):
        code, report = tool(root, tmp_path / (argv[0] + ".json"), *argv)
        assert code == 0 and "refused" not in report, (argv, report.get("refused"))
    # the reset on its own fresh card: softreset and smc-halt above leave the fake's
    # SMC halted, and a halted SMC makes the gfx scope skip rather than run
    fresh_root = build(tmp_path / "fresh", "--unposted")
    code, report = tool(fresh_root, tmp_path / "reset.json", "reset")
    assert code == 0 and "refused" not in report and "skipped" not in report
    assert report["mmio_live_after"] is True and report["posted_after"] is False
    assert dword(dev_path(fresh_root) / "config", 0x7C) == MAGIC


def test_a_dead_card_fails_both_witnesses_and_every_gate(tmp_path):
    """The refusal each mode gives is unchanged wording, now carried by the new witness."""
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "probe.json", "probe")
    assert code == 0
    assert report["bif_reset_en"] == "0xffffffff" and report["mmio_live"] is False
    assert report["posted"] is False and report["posted_agrees"] is True
    for argv in (["reset"], ["softreset"], ["smc-halt"], ["mirror-probe"], ["baco"],
                 ["snap", "--regs", str(REGS), "--mark"]):
        code, report = tool(root, tmp_path / (argv[0] + ".json"), *argv)
        assert code == 2 and "BAR5 not live" in report["refused"], (argv, report.get("refused"))


# ---------------------------------------------------------------- reset, gfx scope

def test_gfx_scope_runs_qemus_sequence_in_order(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root, ["reset"])
    assert code == 0 and report["scope"] == "gfx"
    (magic_at,) = magic_index(log)
    before_magic = mmio_writes(log[:magic_at])
    after_magic = mmio_writes(log[magic_at + 1:])
    assert before_magic == [(0x200, 0x80000004), (0x200, 0x80000370),     # SMC running?
                            (0x200, 0xC00C0000), (0x200, 0xC0000010),     # fuse, misc: no toggle
                            (0x200, 0xC00C0000), (0x200, 0xC0000010)]     # the guard, at the write
    assert after_magic == [(0x200, 0x80000004), (0x200, 0x80000370),     # state after the magic
                           (0x200, 0x80000000), (0x204, 0x00020103),    # SMC reset
                           (0x200, 0x80000004), (0x204, 0x00020103),    # clock disable
                           (0x200, 0x80000004), (0x200, 0x80000370)]    # state after the halt
    assert report.get("gfx_only_toggled", False) is False and report["gfx_only_a_b"] == [True, False]
    assert report["scope_at_write"] == "gfx" and report["misc_at_write"] == "0x00020102"
    assert report["verdict"]["magic_accepted_by_raw_path"] is True
    assert report["after_smc_halt"]["smc_running"] is False
    assert dword(dev_path(root) / "config", 0x7C) == MAGIC
    assert_command_restored(dev_path(root) / "config")


def test_gfx_scope_toggles_when_the_bits_compare_equal(tmp_path, monkeypatch, capsys):
    root = build(tmp_path, "--toggle")
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root, ["reset"])
    assert code == 0 and report["gfx_only_a_b"] == [True, True]
    assert report["gfx_only_toggled"] is True
    assert report["scope_at_write"] == "gfx"            # the toggle took, and the guard saw it
    assert mmio_writes(log)[4] == (0x204, 0x00020140)   # misc ^ 2, written through the index left at misc
    assert dword(dev_path(root) / "config", 0x7C) == MAGIC


def test_the_three_smc_fields_read_the_same_witness_three_ways(tmp_path):
    """One dword at 0x204, sampled eight times: the fields separate the clock from the
    range the counter fetches from, and on a flat file nothing moves."""
    shapes = (("plain", [], (True, True, False, True)),
              ("clock-off", ["--smc-stopped"], (False, True, False, False)),
              ("rom", ["--smc-rom"], (True, False, False, False)))
    for name, opts, want in shapes:
        root = build(tmp_path / name, *opts)
        code, report = tool(root, tmp_path / (name + ".json"), "probe")
        assert code == 0, report
        got = (report["smc_clock_on"], report["smc_firmware"],
               report["smc_pc_moving"], report["smc_running"])
        assert got == want, (name, got, want)
        assert len(report["smc_pc_samples"]) == 8
        assert report["smc_pc_low"] == report["smc_pc_high"] == report["smc_pc_c"]


def test_eight_counter_samples_cost_one_index_write(tmp_path, monkeypatch, capsys):
    """The claim behind smc_pc_moving: the fetch is caught moving without eight index
    writes disturbing the card, so no mode's timing changes."""
    hcr = load_tool()
    root = build(tmp_path)
    pcs = [0x20100, 0x20104, 0x20108, 0x20110, 0x20118, 0x20120, 0x20128, 0x20130]
    seen = []
    orig_rd = hcr.Bar.rd

    def rd(bar_self, off):
        if off == hcr.SMC_IND_DATA:
            seen.append(off)
            if len(seen) == 1:
                return 0x00000000                  # the first data read is the clock: bit 0 clear
            return pcs[len(seen) - 2]
        return orig_rd(bar_self, off)

    monkeypatch.setattr(hcr.Bar, "rd", rd)
    code, report, log, _ = inprocess(hcr, monkeypatch, capsys, root, ["probe"])
    assert code == 0
    assert len(seen) == 9                          # one clock read, then eight counter samples
    assert report["smc_pc_moving"] is True and report["smc_firmware"] is True
    assert report["smc_pc_low"] == "0x00020100" and report["smc_pc_high"] == "0x00020130"
    assert mmio_writes(log) == [(0x200, 0x80000004), (0x200, 0x80000370)]


def test_gfx_scope_refuses_a_stopped_clock_even_when_forced(tmp_path):
    """The clock field is not overridable: with no fetch running the write finds
    nothing, and the refusal names the primitive that turns the clock on."""
    root = build(tmp_path, "--smc-stopped")
    config = dev_path(root) / "config"
    code, report = tool(root, tmp_path / "plain.json", "reset")
    assert code == 2 and "the SMC clock is off" in report["refused"]
    assert "smc-start" in report["refused"]
    assert dword(config, 0x7C) == 0
    code, report = tool(root, tmp_path / "forced.json", "reset", "--force")
    assert code == 2 and "the SMC clock is off" in report["refused"]
    assert dword(config, 0x7C) == 0


def test_gfx_scope_skips_a_rom_running_smc_unless_forced(tmp_path):
    """The firmware field is the overridable one, and the force says what it overrode."""
    root = build(tmp_path, "--smc-rom")
    config = dev_path(root) / "config"
    code, report = tool(root, tmp_path / "plain.json", "reset")
    assert code == 0 and "boot ROM" in report["skipped"] and dword(config, 0x7C) == 0
    assert report["before"]["smc_clock_on"] is True and report["before"]["smc_firmware"] is False
    root = build(tmp_path / "fresh", "--smc-rom")
    code, report = tool(root, tmp_path / "forced.json", "reset", "--force")
    assert code == 0 and "skipped" not in report and report["forced_over"] == "smc_firmware"
    assert dword(dev_path(root) / "config", 0x7C) == MAGIC


def test_gfx_scope_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "reset")
    assert code == 2 and "BAR5 not live" in report["refused"]
    assert dword(dev_path(root) / "config", 0x7C) == 0


# ---------------------------------------------------------------- reset, full scope

def test_full_scope_refuses_a_dead_card_whose_scope_cannot_be_read(tmp_path, monkeypatch, capsys):
    """The full scope is still a config write: the guard must read the scope first.
    A dead path cannot name a scope, so the write is refused rather than unproven."""
    hcr = load_tool()
    root = build(tmp_path, "--mmio-dead")
    config = dev_path(root) / "config"
    code, report, log, _ = inprocess(hcr, monkeypatch, capsys, root,
                                     ["reset", "--scope", "full"])
    assert code == 2 and "scope" in report["refused"]
    assert report["scope_at_write"] == "dead-index"
    assert [e for e in log if e[0] == "config"] == [("config", 4, 0x0002), ("config", 4, 0x0142)]
    assert dword(config, 0x7C) == 0
    assert mmio_writes(log) == [(0x200, hcr.FUSE_IDX), (0x200, hcr.MISC_IDX)]

    root = build(tmp_path / "second", "--mmio-dead")
    code, report, log, _ = inprocess(hcr, monkeypatch, capsys, root,
                                     ["reset", "--scope", "full", "--smc-halt"])
    assert code == 2 and "scope" in report["refused"]
    assert "after_smc_halt" not in report


def test_full_scope_reads_the_scope_but_leaves_the_smc_alone_on_a_live_card(tmp_path, monkeypatch, capsys):
    hcr = load_tool()
    root = build(tmp_path)
    code, report, log, _ = inprocess(hcr, monkeypatch, capsys, root, ["reset", "--scope", "full"])
    (magic_at,) = magic_index(log)
    assert code == 0 and report["scope"] == "full"
    assert mmio_writes(log[:magic_at]) == [(0x200, hcr.FUSE_IDX), (0x200, hcr.MISC_IDX)]
    assert report["scope_at_write"] == "gfx"                        # the card was already GFX
    assert all(off == 0x200 for off, _ in mmio_writes(log[magic_at + 1:]))
    assert "after_smc_halt" not in report and report["smc_halt_planned"] is False

    root = build(tmp_path / "second")
    code, report, log, _ = inprocess(hcr, monkeypatch, capsys, root, ["reset", "--scope", "full", "--smc-halt"])
    assert report["smc_halt_planned"] is True and report["after_smc_halt"]["smc_running"] is False


def test_quiesce_runs_the_engine_halts_before_the_magic(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["reset", "--scope", "full", "--quiesce"])
    (magic_at,) = magic_index(log)
    head = mmio_writes(log[:magic_at])
    assert head[:6] == [(0x86D8, 0x15000000), (0x8234, 0x50000000), (0xD048, 0x00000001),
                        (0xD848, 0x00000001), (0xC300, 0x00000000), (0xC1A8, 0x00000000)]
    assert 0x30800 in {off for off, _ in head[6:]}                 # the serdes index sweep
    assert "MC idle" in report["steps"]


# ---------------------------------------------------------------- softreset

def test_softreset_is_mmio_only_and_pulses_grbm_then_srbm(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    config = dev_path(root) / "config"
    pristine = config.read_bytes()
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root, ["softreset"])
    assert code == 0
    assert config.read_bytes() == pristine                           # no config write anywhere
    writes = mmio_writes(log)
    grbm = writes.index((0x8020, GRBM_BITS))
    srbm = writes.index((0xE60, SRBM_BITS))
    halt = writes.index((0x200, 0x80000000))
    assert grbm < srbm < halt
    assert writes[grbm + 1] == (0x8020, 0) and writes[srbm + 1] == (0xE60, 0)
    assert writes[2] == (0x86D8, 0x15000000)                          # after the SMC state read, the quiesce
    assert report["verdict"]["smc_running_after"] is False
    assert report["witness_before"] == report["witness_after"] == {
        "cp_stat": "0x00000000", "cpf_status": "0x00000000", "stalled1": "0x00000000",
        "stalled2": "0x00000000", "stalled3": "0x00000000"}


def test_softreset_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "softreset")
    assert code == 2 and "MMIO only" in report["refused"]


def test_softreset_srbm_extra_pulses_one_added_named_bit(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["softreset", "--srbm-extra", "0x800"])
    assert code == 0
    assert report["srbm_extra"] == "0x00000800"
    assert report["srbm_bits"] == "0x00100840"
    writes = mmio_writes(log)
    assert (0xE60, 0x00100840) in writes and (0xE60, 0) in writes
    assert any("SRBM_SOFT_RESET bits added to the DMA pair: MC (mask 0x00000800)" in s
               for s in report["steps"])
    assert report["srbm_extra_names"] == ["MC"]
    assert "SRBM_SOFT_RESET pulsed over bits 0x00100840" in " | ".join(report["steps"])


def test_softreset_srbm_extra_default_changes_nothing(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root, ["softreset"])
    assert code == 0 and "srbm_extra" not in report and "srbm_bits" not in report
    assert (0xE60, SRBM_BITS) in mmio_writes(log)


def test_softreset_refuses_an_unnamed_srbm_bit(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["softreset", "--srbm-extra", "0x1"])
    assert code == 2 and "unnamed SRBM_SOFT_RESET bits" in report["refused"]


# ---------------------------------------------------------------- the config mirror

def inprocess_mirror(hcr, monkeypatch, capsys, root, argv, narrow=False):
    """Run main() in-process with the mirror simulated: reads in MMIO 0x4000-0x40ff
    return config 0x00-0xff, and writes there land in config space only while
    MM_WR_TO_CFG_EN (resource5 0x544c bit 3) is set. Every write is logged.
    With narrow=True the 16-bit and 8-bit accessors are simulated the same way."""
    log = []
    orig_wr, orig_rd, orig_cfg_write = hcr.Bar.wr, hcr.Bar.rd, hcr.Dev.cfg_write
    cfg_path = dev_path(root) / "config"
    res_path = dev_path(root) / "resource5"

    def rd(bar_self, off):
        if 0x4000 <= off < 0x4100:                      # the read side, unconditional
            return struct.unpack_from("<I", cfg_path.read_bytes(), off - 0x4000)[0]
        return orig_rd(bar_self, off)

    def wr(bar_self, off, val):
        log.append(("mmio", off, val & 0xFFFFFFFF))
        orig_wr(bar_self, off, val)
        if 0x4000 <= off < 0x4100 and orig_rd(bar_self, hcr.MM_CFGREGS_CNTL) & hcr.MM_WR_TO_CFG_EN:
            data = bytearray(cfg_path.read_bytes())
            struct.pack_into("<I", data, off - 0x4000, val & 0xFFFFFFFF)
            cfg_path.write_bytes(bytes(data))

    def narrow_data(bar_self, off, n):
        """The read side: the window aliases config, everything else reads the file."""
        if 0x4000 <= off < 0x4100:
            fd, path = os.open(cfg_path, os.O_RDONLY), cfg_path
            data = os.pread(fd, n, off - 0x4000)
            os.close(fd)
            return int.from_bytes(data, "little")
        fd = os.open(res_path, os.O_RDONLY)
        data = os.pread(fd, n, off)
        os.close(fd)
        return int.from_bytes(data, "little")

    def wr_n(bar_self, off, val, n):
        log.append(("mmio%d" % n, off, val & ((1 << (n * 8)) - 1)))
        raw = (val & ((1 << (n * 8)) - 1)).to_bytes(n, "little")
        fd = os.open(res_path, os.O_RDWR)
        os.pwrite(fd, raw, off)
        os.close(fd)
        if 0x4000 <= off < 0x4100 and orig_rd(bar_self, hcr.MM_CFGREGS_CNTL) & hcr.MM_WR_TO_CFG_EN:
            fd = os.open(cfg_path, os.O_RDWR)
            os.pwrite(fd, raw, off - 0x4000)
            os.close(fd)

    def cfg_write(dev_self, off, size, val):
        log.append(("config", off, val))
        return orig_cfg_write(dev_self, off, size, val)

    clock = FakeTime()
    monkeypatch.setattr(hcr.Bar, "rd", rd)
    monkeypatch.setattr(hcr.Bar, "wr", wr)
    if narrow:
        monkeypatch.setattr(hcr.Bar, "rd16", lambda s, o: narrow_data(s, o, 2))
        monkeypatch.setattr(hcr.Bar, "rd8", lambda s, o: narrow_data(s, o, 1))
        monkeypatch.setattr(hcr.Bar, "wr16", lambda s, o, v: wr_n(s, o, v, 2))
        monkeypatch.setattr(hcr.Bar, "wr8", lambda s, o, v: wr_n(s, o, v, 1))
    monkeypatch.setattr(hcr.Dev, "cfg_write", cfg_write)
    monkeypatch.setattr(hcr, "time", clock)
    monkeypatch.setattr(sys, "argv", [str(TOOL), *argv, "--sysfs-root", str(root)])
    with pytest.raises(SystemExit) as caught:
        hcr.main()
    report = json.loads(capsys.readouterr().out)
    return caught.value.code, report, log, clock


def test_mirror_probe_sees_no_mirror_on_the_flat_fake_and_restores(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    config = dev_path(root) / "config"
    il_before = dword(config, 0x3C)
    code, report = tool(root, tmp_path / "o.json", "mirror-probe")
    m = report["mirror"]
    assert code == 0
    assert m["mirror_exists_read"] is False                          # the flat fake cannot alias
    assert m["il_test"]["delivered"] is False
    assert m["il_test"]["config_after"] == m["il_test"]["config_before"] == "0x%08x" % il_before
    assert m["verdict"] == "no mirror on reads or writes"
    assert dword(res, 0x544C) == 0                                   # the enable bit is cleared again
    assert dword(res, 0x403C) == 0                                   # the fake's window is restored
    assert dword(config, 0x3C) == il_before                          # config space untouched
    assert_command_restored(config)


def test_mirror_probe_delivers_through_a_simulated_mirror(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess_mirror(load_tool(), monkeypatch, capsys, root,
                                            ["mirror-probe"])
    m = report["mirror"]
    assert code == 0
    assert m["mirror_exists_read"] is True
    assert m["witness"]["0x00"]["mmio"] == m["witness"]["0x00"]["config"] == "0x67b01002"
    assert m["il_test"]["delivered"] is True and m["il_test"]["other_bytes_kept"] is True
    assert m["il_restored"] is True and m["enable_cleared"] is True
    assert m["verdict"] == "MMIO writes reach config space"
    writes = [(off, val) for kind, off, val in log if kind == "mmio"]
    assert writes[:2] == [(0x200, 0x80000004), (0x200, 0x80000370)]   # the envelope's SMC reading
    assert writes[2] == (0x544C, 8)                                   # the enable bit, everything else kept
    assert writes[3] == (0x403C, 0x5A)                                # the test write: IL byte 0x5A
    assert writes[4] == (0x403C, 0)                                   # the restore, the fake's original 0
    assert writes[-1] == (0x544C, 0)                                  # cleared again
    assert_command_restored(dev_path(root) / "config")


def test_mirror_probe_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "mirror-probe")
    assert code == 2 and "mirror test is MMIO" in report["refused"]


def test_mirror_reset_writes_the_magic_through_the_simulated_mirror(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    config = dev_path(root) / "config"
    code, report, log, _ = inprocess_mirror(load_tool(), monkeypatch, capsys, root,
                                            ["mirror-reset"])
    assert code == 0 and report["scope"] == "mirror"
    writes = [(off, val) for kind, off, val in log if kind == "mmio"]
    enables = [w for w in writes if w[0] == 0x544C]
    assert enables == [(0x544C, 8), (0x544C, 0)]                      # enable, then cleared again
    assert (0x407C, MAGIC) in writes
    assert dword(config, 0x7C) == MAGIC                              # the mirror delivered it
    assert report["verdict"]["magic_at_config_0x7c"] is True
    assert report["verdict"]["mmio_live_after"] is True
    assert report["poll"]["reads"] > 0 and report["poll"]["ffffffff_reads"] == 0
    assert_command_restored(config)


def test_mirror_reset_shares_the_gfx_scope_s_smc_guard(tmp_path):
    """One guard for both paths that deliver the magic: a stopped clock refuses, a
    ROM-running SMC skips, and nothing reaches config space or the mirror window."""
    for shape, expect in (("smc-stopped", 2), ("smc-rom", 0)):
        root = build(tmp_path / shape, "--" + shape)
        config = dev_path(root) / "config"
        res = dev_path(root) / "resource5"
        code, report = tool(root, tmp_path / (shape + ".json"), "mirror-reset")
        assert code == expect, (shape, report)
        assert dword(config, 0x7C) == 0 and dword(res, 0x407C) == 0   # nothing was written


def test_mirror_reset_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "mirror-reset")
    assert code == 2 and "mirror reset writes through MMIO" in report["refused"]


def test_smc_halt_halts_the_flat_fake(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    code, report = tool(root, tmp_path / "o.json", "smc-halt")
    assert code == 0
    assert report["smc_before"]["smc_running"] is True
    assert report["reset_cntl_before"] == "0x00020102"
    assert report["clock_cntl_before"] == "0x00020102"
    assert report["smc_after"]["smc_running"] is False
    assert report["verdict"] == {"smc_running_before": True,
                                 "smc_running_after": False,
                                 "clock_cntl_0_after": "0x00020103",
                                 "pc_after": "0x00020103"}
    assert dword(res, 0x204) == 0x00020103                          # |= 1 twice
    assert_command_restored(dev_path(root) / "config")


def test_smc_halt_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "smc-halt")
    assert code == 2 and "SMC halt is MMIO" in report["refused"]


# ---------------------------------------------------------------- smc-start and pc-trace

class StuckBar:
    """A bar whose SMC data window ignores writes: the bit the card will not give up."""

    def __init__(self, values):
        self.mem = dict(values)
        self.writes = []

    def rd(self, off):
        return self.mem.get(off, 0)

    def wr(self, off, val):
        self.writes.append((off, val & 0xFFFFFFFF))

    def smc_rd(self, idx):
        self.wr(0x200, idx)
        return self.rd(0x204)


def test_smc_start_writes_only_the_two_smc_registers_in_the_drivers_order(tmp_path, monkeypatch, capsys):
    """The order both drivers use, the whitelist honoured, and the clock turned on."""
    root = build(tmp_path, "--smc-stopped")
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["smc-start", "--ms", "4"])
    assert code == 0, report
    writes = mmio_writes(log)
    assert {off for off, _ in writes} == {0x200, 0x204}          # only the indirect pair is touched
    data = [val for off, val in writes if off == 0x204]
    assert data[:2] == [0x00020102, 0x00020102]                  # clock cleared, then reset released
    assert report["before"]["smc_clock_on"] is False and report["before"]["smc_pc_c"] == "0x00020103"
    assert report["clock_cntl_readback"] == "0x00020102" and report["reset_cntl_readback"] == "0x00020102"
    assert report["verdict"]["clock_on_after"] is True
    assert report["verdict"]["range"] == "stuck"                 # one fixed dword on the flat fake
    assert report["firmware_flags"]["interrupts_enabled"] is False
    assert "no SRAM was written" in report["verdict"]["note"]


def test_smc_start_refuses_a_bit_that_stays_set():
    """A readback that still shows the bit is a refusal, and the refusal says where it stopped."""
    hcr = load_tool()
    bar, rep = StuckBar({0x204: 0x00020103}), {"steps": []}
    with pytest.raises(hcr.Refused) as caught:
        hcr.smc_start(bar, rep)
    assert "clock disable bit is still set" in str(caught.value)
    assert [val for off, val in bar.writes if off == 0x204] == [0x00020102]   # one control write, no more
    assert rep["clock_cntl_readback"] == "0x00020103"
    assert rep["smc_after_attempt"]["smc_clock_on"] is False
    assert "reset_cntl_readback" not in rep


def test_a_dead_smc_index_refuses_a_write_and_a_trace_records_it(tmp_path):
    """An all-ones indirect read is the path answering nothing. A mode that would
    write refuses before it writes; a read-only trace records the dead samples as
    data and lets the window alone."""
    root = build(tmp_path, "--smc-index-dead")
    res = dev_path(root) / "resource5"
    code, report = tool(root, tmp_path / "start.json", "smc-start")
    assert code == 2 and "indirect path answers nothing" in report["refused"], report
    code, report = tool(root, tmp_path / "trace.json", "pc-trace", "--ms", "4")
    assert code == 0, report
    assert report["trace"]["range"] == "dead"
    assert report["trace"]["dead_samples"] == report["trace"]["count"] > 0
    assert report["smc"]["smc_dead_index"] is True
    assert dword(res, 0x204) == 0xFFFFFFFF                        # the data window was never written


def test_the_trace_shape_and_its_csv(tmp_path):
    root = build(tmp_path)
    out = tmp_path / "trace.json"
    code, report = tool(root, out, "pc-trace", "--ms", "12")
    assert code == 0, report
    tr = report["trace"]
    assert tr["count"] == len(tr["samples"]) > 1
    assert tr["range"] == "stuck" and tr["pc_moving"] is False
    assert tr["pc_low"] == tr["pc_high"] == "0x00020102"
    assert report["verdict"] == {"pc_moving": False, "range": "stuck",
                                 "pc_low": "0x00020102", "pc_high": "0x00020102",
                                 "samples": tr["count"]}
    lines = Path(report["trace_csv"]).read_text().strip().split("\n")
    assert lines[0] == "t_ms,pc" and len(lines) - 1 == tr["count"]
    assert all(line.endswith(",0x00020102") for line in lines[1:])
    assert [s["t_ms"] for s in tr["samples"]] == sorted(s["t_ms"] for s in tr["samples"])


def test_the_range_class_reads_three_scripted_sequences():
    hcr = load_tool()
    assert hcr.pc_range([0x20100, 0x20140, 0x21000]) == "firmware"
    assert hcr.pc_range([0x032bc, 0x03370]) == "rom"
    assert hcr.pc_range([0x03370, 0x20104]) == "mixed"
    assert hcr.pc_range([0x20100, 0x20100]) == "stuck"
    assert hcr.pc_range([0xFFFFFFFF, 0xFFFFFFFF]) == "dead"


# ---------------------------------------------------------------- reset --pc-trace

def test_a_traced_reset_sits_between_its_two_trace_segments(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["reset", "--scope", "full", "--pc-trace"])
    assert code == 0, report
    pc_read = (0x200, 0x80000370)
    (magic_at,) = magic_index(log)
    assert pc_read in mmio_writes(log[:magic_at])                # sampled before the write
    assert pc_read in mmio_writes(log[magic_at + 1:])            # and after it
    assert report["trace_pre"]["count"] > 0 and report["trace_after_cfg"]["count"] > 0
    assert report["trace_after_cfg"]["samples"][0]["t_ms"] >= 0     # measured from the write
    assert "at least 500 ms before its halt" in report["timing_note"]


def test_a_traced_reset_adds_nothing_but_counter_reads(tmp_path, monkeypatch, capsys):
    """The untraced sequence stays exactly as it was proven: a trace is a read."""
    root = build(tmp_path)
    _, plain_rep, plain, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                       ["reset", "--scope", "full"])
    root2 = build(tmp_path / "second")
    _, traced_rep, traced, _ = inprocess(load_tool(), monkeypatch, capsys, root2,
                                         ["reset", "--scope", "full", "--pc-trace"])
    pc_read = (0x200, 0x80000370)
    plain_writes = [w for w in mmio_writes(plain) if w != pc_read]
    traced_writes = [w for w in mmio_writes(traced) if w != pc_read]
    assert traced_writes == plain_writes
    assert [e for e in traced if e[0] == "config"] == [e for e in plain if e[0] == "config"]
    assert traced_rep["scope"] == plain_rep["scope"] == "full"
    assert set(traced_rep["poll"]) == set(plain_rep["poll"])      # the poll inside is the same one


def test_the_post_halt_trace_exists_only_when_the_halt_ran(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root, ["reset", "--pc-trace"])
    assert code == 0 and report["smc_halt_planned"] is True and "trace_after_halt" in report
    root = build(tmp_path / "second")
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["reset", "--pc-trace", "--no-smc-halt"])
    assert code == 0 and report["smc_halt_planned"] is False and "trace_after_halt" not in report
    root = build(tmp_path / "third", "--mmio-dead")
    code, report = tool(root, tmp_path / "dead-trace.json", "reset", "--scope", "full", "--pc-trace")
    assert code == 2 and "cannot be read" in report["refused"]
    assert dword(dev_path(root) / "config", 0x7C) == 0         # refused before the write


def test_mirror_write_narrow_writes_a_mirrorless_card_and_restores(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    config = dev_path(root) / "config"
    il_before = dword(config, 0x3C)
    code, report = tool(root, tmp_path / "o.json", "mirror-write")
    m = report["mirror_write"]
    assert code == 0
    assert m["cntl_readback_after_0x8"] == "0x00000008"             # 0x8 sticks on the fake
    assert [r["delivered"] for r in m["writes"]] == [False, False, False]
    assert [r["mmio_reflects"] for r in m["writes"]] == [True, True, True]
    assert m["verdict"]["il_restored_config"] is True
    assert m["verdict"]["il_restored_mmio"] is True
    assert m["verdict"]["enable_cleared"] is True
    assert dword(config, 0x3C) == il_before                        # config space untouched
    assert dword(res, 0x544C) == 0                                 # the enable bit is cleared
    assert dword(res, 0x403C) == 0                                 # the fake's window restored
    assert_command_restored(config)


def test_mirror_write_delivers_through_a_simulated_mirror_at_all_widths(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    config = dev_path(root) / "config"
    code, report, log, _ = inprocess_mirror(load_tool(), monkeypatch, capsys, root,
                                            ["mirror-write"], narrow=True)
    m = report["mirror_write"]
    assert code == 0
    assert m["cntl_readback_after_0x8"] == "0x00000008"
    widths = {r["width"]: r for r in m["writes"]}
    assert widths["dword"]["delivered"] is True
    assert widths["halfword"]["delivered"] is True
    assert widths["byte"]["delivered"] is True
    assert widths["dword"]["written"] == "0x0000005a"
    assert widths["halfword"]["written"] == "0x00a6"
    assert widths["byte"]["written"] == "0x77"
    assert all(r["other_lanes_kept"] for r in m["writes"])
    assert m["verdict"]["il_restored_config"] is True
    assert m["verdict"]["il_restored_mmio"] is True
    kinds = [(k, o, v) for k, o, v in log if k.startswith("mmio")]
    assert kinds == [("mmio", 0x200, 0x80000004), ("mmio", 0x200, 0x80000370),   # the SMC reading
                     ("mmio", 0x544C, 8),
                     ("mmio", 0x403C, 0x5A),
                     ("mmio2", 0x403C, 0xA6),
                     ("mmio1", 0x403C, 0x77),
                     ("mmio", 0x403C, 0),
                     ("mmio", 0x544C, 0)]
    assert_command_restored(config)


def test_mirror_write_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "mirror-write")
    assert code == 2 and "mirror write test is MMIO" in report["refused"]


# ---------------------------------------------------------------- baco

class DictBar:
    def __init__(self, values=None):
        self.mem = dict(values or {})
        self.writes = []

    def rd(self, off):
        return self.mem.get(off, 0)

    def wr(self, off, val):
        self.writes.append((off, val))
        self.mem[off] = val


def test_baco_engine_applies_each_command_and_names_a_failing_row():
    hcr = load_tool()
    row = lambda cmd, **kw: {"cmd": cmd, "mm": 0x80, "mm_name": "mmX", "mask": 0, "shift": 0,
                             "timeout": 0, "val": 0, "mask_name": "m", **kw}   # noqa: E731
    bar = DictBar({0x200: 0x18})                 # mm 0x80 is BAR5 byte 0x200
    ok, info = hcr.baco_engine(bar, [
        row("CMD_READMODIFYWRITE", mask=0xF0, val=0x5),     # (0x18 & ~0xF0) | 0x5 = 0x0D
        row("CMD_WRITE", val=0x3, shift=4),                 # 0x30
        row("CMD_WAITFOR", mask=0x30, val=0x30),            # satisfied at once
        row("CMD_DELAY_MS", timeout=20),
    ])
    assert ok is True and info == {}
    assert bar.writes == [(0x200, 0x0D), (0x200, 0x30)]
    bar = DictBar({0x200: 0x18})
    ok, info = hcr.baco_engine(bar, [row("CMD_WAITFOR", mask=0x40, val=0x40)])
    assert ok is False and info["row"] == 0 and info["reg"] == "mmX"
    assert info["expected"] == "0x40" and info["last_read"] == "0x00000018"
    ok, info = hcr.baco_engine(bar, [row("CMD_BOGUS")])
    assert ok is False and info["error"] == "unknown command"


def test_baco_cycle_stops_bounded_at_the_bit_only_the_chip_sets(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, clock = inprocess(load_tool(), monkeypatch, capsys, root, ["baco"])
    assert code == 0
    assert report["in_baco_before"] is False and report["caps_before"]["fusestrap_px_capable"] is False
    stages = report["stages"]
    assert [(s["kind"], s["table"], s["ok"]) for s in stages] == [
        ("enter", "gpio_tbl", True), ("enter", "enable_fb_req_rej_tbl", True),
        ("enter", "use_bclk_tbl", True), ("enter", "turn_off_plls_tbl", True),
        ("enter", "enter_baco_tbl", False)]
    refusal = stages[-1]
    assert refusal["row"] == 9 and refusal["reg"] == "mmBACO_CNTL"
    assert "BACO_MODE" in refusal["mask_name"] and refusal["expected"] == "0x40"
    assert report["verdict"]["baco_refused"] is True and report["verdict"]["failed_stage"] == "enter"
    assert report["mmio_live_after"] is True and report["in_baco_after"] is False
    assert dword(dev_path(root) / "resource5", 0x5394) == 0x0B      # rows 0 to 8: bits 0, 1, 3
    assert dword(dev_path(root) / "config", 0x7C) == 0
    assert all(round(s * 1000) in (1, 20, 50) for s in clock.slept)     # only the waits and gaps the tables carry
    assert_command_restored(dev_path(root) / "config")


def test_baco_exit_is_bounded_too(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    code, report, log, clock = inprocess(load_tool(), monkeypatch, capsys, root,
                                         ["baco", "--baco-action", "exit"])
    refusal = report["stages"][-1]
    assert refusal["table"] == "exit_baco_tbl" and refusal["row"] == 4 and refusal["kind"] == "exit"
    assert "PWRGOOD_BF" in refusal["mask_name"]
    assert clock.slept.count(0.02) == 2                    # the regulator gap and the table's 20 ms
    assert "left_baco" not in report["verdict"]
    assert dword(dev_path(root) / "resource5", 0x5394) == 0x10


def test_baco_refuses_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "baco")
    assert code == 2 and "BACO drives" in report["refused"]


# ---------------------------------------------------------------- snap, unmark, diff

def test_snap_mark_unmark_and_diff_judge_a_cleared_sentinel(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    ev = tmp_path / "ev"
    ev.mkdir()
    code, fresh = tool(root, ev / "fresh.json", "snap", "--regs", str(REGS), "--label", "fresh")
    assert code == 0 and fresh["mmio_live"] is True and fresh["regs"]["SCRATCH_REG0"]["value"] == "0x00000000"
    code, dirty = tool(root, ev / "pre.json", "snap", "--regs", str(REGS), "--mark", "--label", "pre")
    assert code == 0 and dirty["regs"]["SCRATCH_REG0"]["marked"] is True
    assert dirty["regs"]["BIOS_SCRATCH_7"].get("marked") is None       # read only, never marked
    assert dword(res, 0x30100) == 0x5EED6F00 and dword(res, 0x5438) == 0x5EED0B1F
    assert dword(res, 0x543C) == 0x5EED0B20                            # the scratch pair both marked
    for off in (0x30100, 0x30104, 0x5438, 0x543C):                     # a reset that cleared them
        put(res, off, 0)
    code, after = tool(root, ev / "post.json", "snap", "--regs", str(REGS), "--label", "post")
    assert code == 0 and after["regs"]["SCRATCH_REG0"]["value"] == "0x00000000"
    code, unmark = tool(root, ev / "unmark.json", "unmark", "--regs", str(REGS), "--pre", str(ev / "pre.json"))
    assert code == 0 and set(unmark["unmark"].values()) == {"not needed (now 0x00000000)"}
    code, diff = tool(root, ev / "diff.json", "diff", "--fresh", str(ev / "fresh.json"),
                      "--dirty", str(ev / "pre.json"), "--after", str(ev / "post.json"))
    assert code == 0
    assert diff["registers"]["SCRATCH_REG0"]["class"] == "cleared"
    assert diff["registers"]["CP_RB0_WPTR"]["class"] == "no-signal"
    assert diff["domains"]["gfx"] == "cleared" and diff["domains"]["bios_scratch"] == "no-evidence"


def test_unmark_restores_a_sentinel_that_survived(tmp_path):
    """The runbook's order: marked snap, the rung, the post snap, then unmark."""
    root = build(tmp_path)
    ev = tmp_path / "ev"
    ev.mkdir()
    code, _ = tool(root, ev / "pre.json", "snap", "--regs", str(REGS), "--mark")
    assert dword(dev_path(root) / "resource5", 0x30100) == 0x5EED6F00
    code, _ = tool(root, ev / "post.json", "snap", "--regs", str(REGS))          # no rung ran
    code, unmark = tool(root, ev / "unmark.json", "unmark", "--regs", str(REGS), "--pre", str(ev / "pre.json"))
    assert code == 0 and unmark["unmark"]["SCRATCH_REG0"] == "restored 0x00000000"
    assert dword(dev_path(root) / "resource5", 0x30100) == 0
    code, diff = tool(root, ev / "diff.json", "diff", "--fresh", str(ev / "pre.json"),
                      "--dirty", str(ev / "pre.json"), "--after", str(ev / "post.json"))
    assert diff["registers"]["SCRATCH_REG0"]["class"] == "kept" and diff["domains"]["gfx"] == "untouched"


def test_snap_refuses_to_mark_a_dead_card(tmp_path):
    root = build(tmp_path, "--mmio-dead")
    code, report = tool(root, tmp_path / "o.json", "snap", "--regs", str(REGS), "--mark")
    assert code == 2 and "--mark refused" in report["refused"]


# ---------------------------------------------------------------- the two tiers

def test_a_snap_leaves_the_smc_index_where_it_found_it(tmp_path):
    """An indirect read addresses a window: what a snap leaves behind changes what
    the next reader sees, so the snap that uses 42 registers restores the index."""
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    put(res, 0x200, 0xC00C0000)               # as if a fuse read had left the index here
    code, report = tool(root, tmp_path / "o.json", "snap", "--regs", str(REGS))
    assert code == 0 and report["smc_index_restored"] is True
    assert dword(res, 0x200) == 0xC00C0000


def test_the_pcie_strap_reads_leave_the_pcie_index(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    put(res, 0x38, 0x14000b0)                 # the pair left pointing at a strap
    code, report = tool(root, tmp_path / "o.json", "snap", "--regs", str(REGS), "--tier2")
    assert code == 0, report
    assert dword(res, 0x38) == 0x14000b0
    assert {"PCIE_STRAP_F0", "PCIE_STRAP_MISC", "PCIE_STRAP_MISC2", "PCIE_STRAP_PI"} \
        <= set(report["regs_tier2"])


def test_tier_2_waits_for_the_flag_and_is_recorded_apart(tmp_path):
    root = build(tmp_path)
    code, narrow = tool(root, tmp_path / "narrow.json", "snap", "--regs", str(REGS))
    assert code == 0 and "regs_tier2" not in narrow and len(narrow["regs"]) == 42
    assert all(e["tier"] == 1 for e in narrow["regs"].values())
    code, wide = tool(root, tmp_path / "wide.json", "snap", "--regs", str(REGS), "--tier2")
    assert code == 0 and len(wide["regs"]) == 42 and len(wide["regs_tier2"]) == 28
    assert wide["regs"]["CONFIG_MEMSIZE"]["tier"] == 1 and wide["regs_tier2"]["CP_STAT"]["tier"] == 2
    assert any("read 42 tier 1 and 28 tier 2" in s for s in wide["steps"])


def test_a_snap_that_finds_auto_increment_set_names_the_anomaly(tmp_path):
    """The text tells the reader what the values above are worth, so it is tested."""
    root = build(tmp_path)
    put(dev_path(root) / "resource5", 0x240, 0x00000001)
    code, report = tool(root, tmp_path / "o.json", "snap", "--regs", str(REGS))
    assert code == 0
    assert "AUTO_INCREMENT_IND_0 is set" in report["smc_auto_increment"]
    assert "ci_smc.c:42" in report["smc_auto_increment"]
    assert any("AUTO_INCREMENT" in s for s in report["steps"])


def test_diff_judges_the_tier_2_readings_and_lists_the_ones_that_moved(tmp_path):
    """The promotion question the two tiers exist to ask: which wide witnesses changed."""
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    ev = tmp_path / "ev"
    ev.mkdir()
    put(res, 0x8680, 0x000000AA)                                     # CP_STAT on the fresh card
    code, _ = tool(root, ev / "fresh.json", "snap", "--regs", str(REGS), "--tier2")
    assert code == 0
    put(res, 0x8680, 0)                                              # and at the trial's start
    code, _ = tool(root, ev / "pre.json", "snap", "--regs", str(REGS), "--tier2")
    put(res, 0x8680, 0x000000BB)                                     # and after the rung
    code, _ = tool(root, ev / "post.json", "snap", "--regs", str(REGS), "--tier2")
    code, diff = tool(root, ev / "diff.json", "diff", "--fresh", str(ev / "fresh.json"),
                      "--dirty", str(ev / "pre.json"), "--after", str(ev / "post.json"))
    assert code == 0, diff
    assert diff["registers_tier2"]["CP_STAT"]["class"] == "changed-other"
    assert diff["tier2_changed"] == ["CP_STAT"]                      # a constant that never moved
    assert diff["registers_tier2"]["CP_MEC_CNTL"]["class"] == "no-signal"
    assert diff["registers"]["CP_RB0_WPTR"]["class"] == "no-signal"   # tier 1 judged as before
    assert not set(diff["registers"]) & set(diff["registers_tier2"])  # and the two never overlap


# ---------------------------------------------------------------- reset --rst-mode

def test_rst_mode_keep_is_the_rule_already_pinned(tmp_path, monkeypatch, capsys):
    """Naming today's behaviour changes none of it: the logs are identical."""
    root = build(tmp_path)
    code_a, unpicked, log_a, _ = inprocess(load_tool(), monkeypatch, capsys, root, ["reset"])
    root2 = build(tmp_path / "second")
    code_b, kept, log_b, _ = inprocess(load_tool(), monkeypatch, capsys, root2,
                                       ["reset", "--rst-mode", "keep"])
    assert code_a == code_b == 0
    assert mmio_writes(log_a) == mmio_writes(log_b)
    assert kept["misc_before"] == "0x00020102" and kept["gfx_only_a_b"] == [True, False]
    assert kept["misc_at_write"] == "0x00020102" and kept["misc_restored"] is None
    assert kept["scope_at_write"] == "gfx"


def test_rst_mode_clear_writes_the_bit_without_comparing_and_restores_it(tmp_path, monkeypatch, capsys):
    """The whole-chip shape: the scope bit down, the config write, the original back."""
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["reset", "--rst-mode", "clear"])
    assert code == 0, report
    assert report["gfx_only_a_b"] == [True, False]           # unequal, so keep would have written nothing
    assert report["misc_before"] == "0x00020102" and report["misc_at_write"] == "0x00020100"
    assert report["scope_at_write"] == "full"                # the explicit clear is the whole-GPU row
    assert report["gfx_only_toggled"] is False
    data = [val for off, val in mmio_writes(log) if off == 0x204]
    assert data[:2] == [0x00020100, 0x00020102]              # bit down for the write, then restored
    assert report["misc_restored"] == "0x00020102" and report["misc_restore_ok"] is True
    assert any("whole-chip" in s for s in report["steps"])
    assert dword(dev_path(root) / "config", 0x7C) == MAGIC


def test_rst_mode_refuses_a_value_the_tool_cannot_carry(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    hcr = load_tool()
    monkeypatch.setattr(hcr, "time", FakeTime())
    monkeypatch.setattr(sys, "argv", [str(TOOL), "reset", "--rst-mode", "both",
                                      "--sysfs-root", str(root)])
    with pytest.raises(SystemExit) as caught:
        hcr.main()
    assert caught.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert dword(dev_path(root) / "config", 0x7C) == 0


def test_rst_mode_refuses_a_scope_that_would_ignore_it(tmp_path):
    """A flag carried but not acted on is worse than a refusal, so it is refused."""
    root = build(tmp_path, "--mmio-dead")
    config = dev_path(root) / "config"
    code, report = tool(root, tmp_path / "o.json", "reset", "--scope", "full",
                        "--rst-mode", "clear")
    assert code == 2 and "do nothing" in report["refused"]
    assert dword(config, 0x7C) == 0


# ---------------------------------------------------------------- reset --mc-stop

def test_mc_stop_writes_fb_off_then_the_blackout_after_the_halts(tmp_path, monkeypatch, capsys):
    """radeon's order, in one row: halt the engines, then close the memory path, then the write."""
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["reset", "--scope", "full", "--quiesce", "--mc-stop"])
    assert code == 0, report
    writes = mmio_writes(log)
    assert writes[0] == (0x86D8, 0x15000000)                    # the quiesce came first
    magic_at = min(i for i, e in enumerate(log) if e[0] == "config" and e[1] == 0x7C)
    fb = mmio_writes(log[:magic_at]).index((0x5490, 0))
    black = mmio_writes(log[:magic_at]).index((0x20AC, 1))
    assert fb < black                                           # FB off, then the channel blacked out
    assert report["mc_stop"] == {"bif_fb_en_before": "0x00000000", "bif_fb_en_readback": "0x00000000",
                                 "blackout_before": "0x00000000", "blackout_readback": "0x00000001"}
    res = dev_path(root) / "resource5"
    assert dword(res, 0x5490) == 0 and dword(res, 0x20AC) == 1   # left as written for the snap to judge


def test_mc_stop_refuses_without_the_quiesce_it_follows(tmp_path):
    root = build(tmp_path)
    res = dev_path(root) / "resource5"
    code, report = tool(root, tmp_path / "o.json", "reset", "--scope", "full", "--mc-stop")
    assert code == 2 and "Add --quiesce" in report["refused"]
    assert dword(res, 0x5490) == 0 and dword(res, 0x20AC) == 0   # neither register touched


# ---------------------------------------------------------------- v2.5's uniform readings

def test_a_two_bit_srbm_mask_is_named_bit_by_bit(tmp_path, monkeypatch, capsys):
    """The step line is read by whoever decides whether the pulse was the one asked for."""
    root = build(tmp_path)
    code, report, log, _ = inprocess(load_tool(), monkeypatch, capsys, root,
                                     ["softreset", "--srbm-extra", "0x8100"])
    assert code == 0, report
    assert report["srbm_extra_names"] == ["GRBM", "SEM"]
    assert report["srbm_bits"] == "0x00108140"
    line = [s for s in report["steps"] if "bits added to the DMA pair" in s]
    assert len(line) == 1 and "GRBM" in line[0] and "SEM" in line[0] and "0x00108140" in line[0]
    assert (0xE60, 0x00108140) in mmio_writes(log)


def test_mc_run_is_recorded_even_on_the_path_that_reads_nothing_else(tmp_path):
    """The config-only rescue path writes no MMIO, yet its report still carries the
    sequencer bit: a bit of an all-ones read says not observed, not running."""
    root = build(tmp_path)
    code, report = tool(root, tmp_path / "live.json", "reset", "--scope", "full")
    assert code == 0 and report["mc_seq_sup_cntl"] == "0x00000000"
    assert report["mc_run"] is False and report["mc_run_after"] is False
    root = build(tmp_path / "dead", "--mmio-dead")
    code, report = tool(root, tmp_path / "dead.json", "probe")
    assert code == 0 and report["mmio_live"] is False
    assert report["mc_run"] is None and report["asic_init_complete"] is None
    assert report["mc_seq_sup_cntl"] == "0xffffffff"


def test_the_modes_that_touch_mmio_also_record_the_three_smc_fields(tmp_path):
    """No verdict should rest on a report that cannot say what the SMC was doing."""
    fields = {"smc_clock_on", "smc_firmware", "smc_pc_moving"}
    for name, argv, key in (("mirror-probe", ["mirror-probe"], "smc"),
                            ("mirror-write", ["mirror-write"], "smc"),
                            ("baco", ["baco"], "smc_before")):
        root = build(tmp_path / name)
        code, report = tool(root, tmp_path / (name + ".json"), *argv)
        assert code == 0, (name, report)
        assert fields <= set(report[key]), (name, report.get(key))
    root = build(tmp_path / "unmark")
    code, _ = tool(root, tmp_path / "marked.json", "snap", "--regs", str(REGS), "--mark")
    assert code == 0
    code, report = tool(root, tmp_path / "unmark.json", "unmark", "--regs", str(REGS),
                        "--pre", str(tmp_path / "marked.json"))
    assert code == 0 and fields <= set(report["smc"])


# ---------------------------------------------------------------- the scope guard and X1n

def test_scope_guard_refuses_a_full_scope_before_the_write():
    """The fuse and the misc bit agree, so the write would be whole-GPU: refused."""
    hcr = load_tool()
    bar, rep = StuckBar({0x204: 0x00020142}), {"steps": []}
    with pytest.raises(hcr.Refused) as caught:
        hcr.guard_scope(bar, rep)
    assert "whole-GPU" in str(caught.value)
    assert rep["scope_at_write"] == "full" and rep["gfx_only_a_b"] == [True, True]


def test_scope_guard_allows_only_an_explicit_clear_to_record_full():
    hcr = load_tool()
    bar, rep = StuckBar({0x204: 0x00020142}), {"steps": []}
    assert hcr.guard_scope(bar, rep, allow_full=True) == "full"
    assert rep["scope_at_write"] == "full"


def test_scope_guard_refuses_a_dead_index_instead_of_inventing_a_scope():
    hcr = load_tool()
    bar, rep = StuckBar({0x204: 0xFFFFFFFF}), {"steps": []}
    with pytest.raises(hcr.Refused) as caught:
        hcr.guard_scope(bar, rep)
    assert "cannot be proven" in str(caught.value)
    assert rep["scope_at_write"] == "dead-index"


def test_rst_mode_set_is_refused_when_the_fuse_makes_it_full(tmp_path):
    """The write can take and still leave a full scope; the guard refuses it."""
    root = build(tmp_path, "--toggle")
    config = dev_path(root) / "config"
    code, report = tool(root, tmp_path / "o.json", "reset", "--rst-mode", "set")
    assert code == 2 and "whole-GPU" in report["refused"]
    assert report["scope_at_write"] == "full"
    assert dword(config, 0x7C) == 0


def test_mirror_reset_runs_the_scope_guard_before_the_mirror_write(tmp_path):
    root = build(tmp_path, "--toggle")
    config = dev_path(root) / "config"
    res = dev_path(root) / "resource5"
    code, report = tool(root, tmp_path / "o.json", "mirror-reset")
    assert code == 2 and "whole-GPU" in report["refused"]
    assert report["scope_at_write"] == "full"
    assert dword(config, 0x7C) == 0 and dword(res, 0x407C) == 0


def test_allow_clock_off_writes_the_magic_and_skips_the_halt(tmp_path):
    """X1n's shape: the SMC was halted before the write, and the report says so."""
    root = build(tmp_path, "--smc-stopped")
    config = dev_path(root) / "config"
    code, report = tool(root, tmp_path / "o.json", "reset", "--force", "--allow-clock-off")
    assert code == 0, report
    assert report["forced_over"] == "smc_clock_off" and report["clock_off_overridden"] is True
    assert report["scope_at_write"] == "gfx"
    assert report["smc_halt"] == "already_off" and "after_smc_halt" not in report
    assert dword(config, 0x7C) == MAGIC


def test_allow_clock_off_is_refused_outside_x1n_s_shape(tmp_path):
    root = build(tmp_path, "--smc-stopped")
    for i, argv in enumerate((["reset", "--allow-clock-off", "--scope", "full"],
                              ["reset", "--allow-clock-off", "--rst-mode", "clear"],
                              ["mirror-reset", "--allow-clock-off"])):
        code, report = tool(root, tmp_path / ("x1n-shape-%d.json" % i), *argv)
        assert code == 2, (argv, report)
        assert ("row only" in report["refused"]
                or "no scope or clock control" in report["refused"]), (argv, report)
        assert dword(dev_path(root) / "config", 0x7C) == 0


def test_a_disabled_device_is_refused_by_name_and_not_called_dead(tmp_path):
    """An undecoded BAR reads all-ones, which is this campaign's dead-card signature.

    On 2026-12-05 a lost host-side enable reference made the BAR answer 0xffffffff, and the reading was taken
    for a dead card. The two states must not look alike, so the refusal names the state and the three commands
    that clear it: a message that says only "dead" invites a power cycle for a host problem.
    """
    hcr = _tool_module()
    resource = tmp_path / "0000:02:00.0" / "resource5"
    resource.parent.mkdir(parents=True)
    resource.write_bytes(b"\x00" * 64)
    config = resource.parent / "config"
    config.write_bytes(b"\x02\x10\xb0\x67" + b"\x40\x01" + b"\x00" * 58)   # memory decode clear
    with pytest.raises(hcr.Refused) as exc:
        hcr.require_memory_decode(str(resource))
    msg = str(exc.value)
    assert "does not decode memory cycles" in msg, msg
    assert "not a dead card" in msg, msg
    assert "echo 1 > /sys/bus/pci/devices/0000:02:00.0/enable" in msg, msg
    assert "vfio-pci/unbind" in msg and "vfio-pci/bind" in msg, msg

    config.write_bytes(b"\x02\x10\xb0\x67" + b"\x42\x01" + b"\x00" * 58)   # memory decode on
    hcr.require_memory_decode(str(resource))      # no raise


def _tool_module():
    spec = importlib.util.spec_from_file_location("hawaii_cfg_reset", str(TOOL))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pwrgood_watch_counts_a_regulator_drop_through_the_wait_polls():
    """B1's decisive witness: PWRGOOD clearing between the power-off write and the
    wait's completion is what the report must show, and a field that keeps its
    value must never be called clear. BACO_CNTL is both the watched register and
    the table's own target in this fake, at its real BAR5 byte."""
    hcr = load_tool()
    row = lambda cmd, **kw: {"cmd": cmd, "mm": 0x14E5, "mm_name": "mmBACO_CNTL", "mask": 0,
                             "shift": 0, "timeout": 0, "val": 0, "mask_name": "m", **kw}   # noqa: E731
    watch = {"samples": []}
    bar = DictBar({0x5394: 0x1E00})            # all four PWRGOOD fields set, BACO_MODE clear
    ok, info = hcr.baco_engine(bar, [row("CMD_WRITE", val=1, shift=8)], watch)
    assert ok is True and info == {}
    got = hcr.summarize_pwrgood(watch["samples"])
    assert got["samples"] == 1, got
    for name in ("pwrgood_bf", "pwrgood_gpio", "pwrgood_mem", "pwrgood_dvo"):
        assert got[name]["clear"] == 0 and got[name]["first_clear_sample"] is None, name
    # the chip answers the write: the BF field drops at the sample taken after the
    # write row, comes back by the wait's first poll, and the wait completes at once
    watch2 = {"samples": []}
    bar2 = DictBar({0x5394: 0x1C00})
    seq = iter([0x1E00, 0x1C00, 0x1E00])

    def answered(off):
        return bar2.mem.get(off) if off != 0x5394 else next(seq, bar2.mem.get(off))
    bar2.rd = lambda off: answered(off)   # noqa: E731
    ok, info = hcr.baco_engine(bar2, [
        row("CMD_WRITE", val=1, shift=8),
        row("CMD_WAITFOR", mask=0x400, val=0x400),
    ], watch2)
    assert ok is True and info == {}
    got2 = hcr.summarize_pwrgood(watch2["samples"])
    assert got2["pwrgood_bf"]["clear"] == 1 and got2["pwrgood_bf"]["first_clear_sample"] == 1, got2
    for name in ("pwrgood_gpio", "pwrgood_mem", "pwrgood_dvo"):
        assert got2[name]["clear"] == 0, name
    assert "gap_mean_s" in got2 and got2["samples"] == 2, got2
    # the row's own cost is recorded against the 5 s bound the table carries
    assert "waits" not in watch, "a table with no WAITFOR row has no wait to time"
    waits = watch2["waits"]
    assert len(waits) == 1, waits
    assert waits[0]["row"] == 1 and waits[0]["reg"] == "mmBACO_CNTL", waits
    assert waits[0]["bound_s"] == hcr.BACO_WAIT_S == 5, waits
    assert waits[0]["ok"] is True and waits[0]["last_read"] == "0x00001e00", waits
    assert 0 <= waits[0]["elapsed_s"] <= waits[0]["bound_s"], waits


def test_baco_cycle_carries_the_pwrgood_watch_and_its_csv(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    out = tmp_path / "baco.json"
    code, report, log, clock = inprocess(load_tool(), monkeypatch, capsys, root,
                                         ["baco", "--out", str(out)])
    assert code == 0
    watched = report["pwrgood_watch"]
    assert watched["samples"] > 0, "the cycle sampled nothing: the witness failed its own question"
    for name in ("pwrgood_bf", "pwrgood_gpio", "pwrgood_mem", "pwrgood_dvo", "baco_mode"):
        assert name in watched, name
        assert isinstance(watched[name]["clear"], int)
    csv = Path(str(out) + ".pwrgood.csv")      # the report's name with the watch's tail
    assert csv.exists() and csv.read_text().startswith("sample,value\n")
    # every table keeps its own cost and the chip's bit after it, and every wait keeps
    # its elapsed beside the bound the table carries
    assert report["stages"], "the cycle ran no table"
    for stage in report["stages"]:
        assert stage["elapsed_s"] >= 0, stage
        assert stage["baco_cntl_after"].startswith("0x"), stage
    assert report["pwrgood_waits"], "a five-table cycle runs WAITFOR rows"
    for wait in report["pwrgood_waits"]:
        # FakeTime advances a second per monotonic() call, so a wait that runs its
        # whole five-second bound lands one tick past it; the field is the row's own
        # cost beside the bound the table carries.
        assert wait["bound_s"] == 5, wait
        assert 0 <= wait["elapsed_s"] <= wait["bound_s"] + 1, wait


class ControlledBar:
    """Serves one prepared value per read, then holds the last one: a stand-in for a
    chip whose answer to POWER_OFF lands between two of the watch's one-ms polls."""

    def __init__(self, values):
        self.planned = list(values.values())
        self.held = self.planned[0]
        self.writes = []
        self.mem = {}

    def rd(self, off):
        if off == 0x200 and self.planned:
            self.held = self.planned.pop(0)
        elif off == 0x200:
            self.held = 0x1F0
        return self.held

    def wr(self, off, val):
        self.writes.append((off, val))
        self.mem[off] = val
        self.held = self.held



def test_smc_sram_reads_the_region_and_compares_it(tmp_path, monkeypatch, capsys):
    """The residue diagnosis reads the SMC SRAM at an address, hashes it and compares it with a
    file. The fake answers every indirect read with its SMC_IND_DATA word, so the region is that
    word repeated."""
    root = build(tmp_path)
    out = tmp_path / "sram.json"
    word = bytes.fromhex("02010200")          # 0x00020102 little endian, the fake's value
    ref = tmp_path / "ref.bin"
    ref.write_bytes(word * 16)
    code, report, log, clock = inprocess(load_tool(), monkeypatch, capsys, root,
                                         ["smc-sram", "--smc-bytes", "64",
                                          "--smc-compare", str(ref), "--out", str(out)])
    assert code == 0
    got = report["smc_sram"]
    assert got["at"] == "0x00020000" and got["bytes"] == 64, got
    assert len(got["digest"]) == 64 and got["all_zero"] is False, got
    assert got["compare"]["equal"] is True and got["compare"]["first_diff"] is None, got
    other = tmp_path / "other.bin"
    other.write_bytes(b"\x00" * 64)
    code, report, *_ = inprocess(load_tool(), monkeypatch, capsys, root,
                                 ["smc-sram", "--smc-bytes", "64",
                                  "--smc-compare", str(other), "--out", str(out)])
    assert code == 0 and report["smc_sram"]["compare"]["equal"] is False
    assert report["smc_sram"]["compare"]["first_diff"] == 0


def test_smc_sram_writes_the_raw_region_when_asked(tmp_path, monkeypatch, capsys):
    root = build(tmp_path)
    out = tmp_path / "sram.json"
    raw = tmp_path / "sram.bin"
    code, report, log, clock = inprocess(load_tool(), monkeypatch, capsys, root,
                                         ["smc-sram", "--smc-bytes", "64",
                                          "--smc-raw", str(raw), "--out", str(out)])
    assert code == 0
    assert raw.read_bytes() == bytes.fromhex("02010200") * 16


def test_smc_sram_clock_on_toggles_and_restores_the_clock(tmp_path, monkeypatch, capsys):
    """A valid SRAM read needs the SMC clock on: with the clock off the indirect port
    answers noise (boot one and two of the SMC-load read it that way). The opt-in
    enables the clock, reads, and restores the word it found - logged in order, so the
    pulse is visible even though the file ends as it started."""
    hcr = load_tool()          # one instance: the patch and the run must share it
    root = build(tmp_path)
    # the fake answers every data read with one word; make the clock read halted
    # (bit 0 set) so the toggle is what the test observes
    orig_smc_rd = hcr.Bar.smc_rd

    def smc_rd(bar_self, idx):
        value = orig_smc_rd(bar_self, idx)
        if idx == hcr.SMC_SYSCON_CLOCK_CNTL_0:
            return value | 1
        return value

    monkeypatch.setattr(hcr.Bar, "smc_rd", smc_rd)
    code, report, log, clock = inprocess(hcr, monkeypatch, capsys, root,
                                         ["smc-sram", "--smc-bytes", "64", "--smc-clock-on"])
    assert code == 0, report
    got = report["smc_sram"]
    assert got.get("clock_toggled") is True, got
    writes = [e for e in log if e[0] == "mmio" and e[1] == hcr.SMC_IND_INDEX
              and e[2] == hcr.SMC_SYSCON_CLOCK_CNTL_0]
    # the clock probe's index, the enable's, the restore's, and the read-back's
    assert len(writes) == 4, log[:8]
    before = got.get("clock_before")
    assert before and int(before, 16) & 1, before     # the modelled clock starts halted
    assert got.get("clock_after") and int(got["clock_after"], 16) & 1, got  # restored


def test_smc_sram_clock_on_refuses_a_dead_clock_read(tmp_path, monkeypatch, capsys):
    """If the clock register reads all ones the indirect path is dead; enabling it is
    meaningless and the mode refuses rather than reading noise as an image."""
    hcr = load_tool()
    root = build(tmp_path)
    orig_rd = hcr.Bar.rd

    def rd(bar_self, off):
        if off == hcr.SMC_IND_DATA:
            return 0xFFFFFFFF
        return orig_rd(bar_self, off)

    monkeypatch.setattr(hcr.Bar, "rd", rd)
    code, report, log, clock = inprocess(hcr, monkeypatch, capsys, root,
                                         ["smc-sram", "--smc-bytes", "64", "--smc-clock-on"])
    assert code != 0
    assert "dead" in json.dumps(report).lower() or "dead" in json.dumps(report)
