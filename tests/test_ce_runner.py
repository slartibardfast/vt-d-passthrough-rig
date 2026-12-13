"""The C-E row runner (plan/0012): eighty judged XP boots in the seeded order.

The registration fixes the terms before the first boot: the order is the seeded
order.tsv (never reshuffled), each row is a state guest of the row's kind and ending
then the judged boot, a state guest that ends other than its arm intended is recorded
and replaced, and the runner skips judged rows and stops at the window's edge.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "ce-run.sh"
ORDER = ROOT / "ce-order.py"


def test_the_runner_takes_the_order_file():
    src = RUNNER.read_text()
    assert "order.tsv" in src, "the rows come from the seeded order file"


def test_each_row_is_a_state_guest_then_the_judged_boot():
    src = RUNNER.read_text()
    assert "capture-reference-boot.sh" in src, "the amdgpu state guest"
    assert "run-experiment.sh" in src, "the xp state guest and the judged boot"
    assert src.index("state guest") < src.index("load-verify.py"), \
        "the judged boot follows the state guest"


def test_the_endings_match_the_registration():
    src = RUNNER.read_text()
    assert "--karg linuxref.poweroff=1" in src, "amdgpu clean ends by its own poweroff"
    assert "--expect working" in src, "amdgpu killed leaves amdgpu working"
    assert "--end quit" in src, "xp killed ends by the monitor quit"
    assert "--hold 300" in src, "xp state guests hold 300s"
    clean_branch = src[src.index("amdgpu-clean)"):src.index("amdgpu-killed)")]
    assert "--expect any" in clean_branch, "the clean arm expects the poweroff"
    killed_branch = src[src.index("amdgpu-killed)"):src.index("xp-clean)")]
    assert "linuxref.poweroff" not in killed_branch, "the killed arm carries no poweroff karg"


def test_a_state_guest_that_ends_otherwise_is_replaced():
    src = RUNNER.read_text()
    assert "session_ready" in src, "the xp state guest's ending is read from its run record"
    assert "linux-reference: poweroff requested" in src, "the amdgpu clean ending is read from serial.log"
    assert "linux-reference: holding" in src, "a held guest is not a powered-off guest"
    assert "replace" in src, "the replacement is recorded as such"


def test_each_arms_check_is_grouped_to_its_own_kind():
    """A && B || C && D parses as ((A && B) || C) && D: the amdgpu check would run last on
    every xp row and read its verdict from a serial.log the xp run never has (measured
    2026-12-13, ce-01: two healthy state guests were eaten that way)."""
    src = RUNNER.read_text()
    assert '{ [ "$kind" = xp ] && xp_ended_as_intended "$dir" "$ending"; }' in src, \
        "the xp arm's check is braced to its kind test"
    assert '{ [ "$kind" = amdgpu ] && amdgpu_ended_as_intended "$dir" "$ending"; }' in src, \
        "the amdgpu arm's check is braced to its kind test"


def test_the_amdgpu_run_directory_comes_from_the_run_line():
    """capture-reference-boot announces its run as `run: <name>` on stdout; the launcher's
    own `run directory:` line never reaches the caller (measured 2026-12-13, ce-03: three
    amdgpu state guests powered off as intended and the runner read none of them)."""
    src = RUNNER.read_text()
    assert 'dir=$(grep -oE \'run directory: .*\' "$out"' not in src, \
        "the broken extraction is gone"
    assert "grep -oE 'run: \\S+' \"$out\"" in src, "the run name comes from the run line"
    assert 'dir="work/runs/$(grep' in src, "the name resolves under work/runs"


def test_the_runner_skips_judged_rows():
    src = RUNNER.read_text()
    assert "verdict.txt" in src, "a judged row is known by its verdict"
    assert "skip" in src.lower(), "the skip is named in the progress log"


def test_the_runner_stops_at_the_window_edge():
    src = RUNNER.read_text()
    assert "1200" in src and "615" in src, "the same window bounds the launcher holds"
    assert "window" in src, "the stop names the window"


def test_the_judged_boot_carries_the_registered_witnesses():
    src = RUNNER.read_text()
    assert "sudo -n /usr/bin/python3 hawaii_cfg_reset.py smc-sram" in src, \
        "smc-sram reads the card as root (resource5 is root-only; measured 2026-12-13)"
    assert "smc-pc-after.py" in src, "the next launch's SMC counter after it"
    assert "intx-" in src, "the interrupt samples ride the row's evidence"


def test_a_dry_run_prints_the_rows_and_boots_nothing(tmp_path):
    import os
    import subprocess
    order = tmp_path / "order.tsv"
    order.write_text(
        "ce-01-xp-killed\nce-02-amdgpu-clean\nce-03-xp-clean\nce-04-amdgpu-killed\n")
    env = dict(os.environ, CE_EVIDENCE=str(tmp_path / "ev"))
    out = subprocess.run(["bash", str(RUNNER), str(order), "--dry-run"],
                         cwd=ROOT, capture_output=True, text=True, timeout=120, env=env)
    assert out.returncode == 0, out.stderr[-400:]
    for tag in ("ce-01-xp-killed", "ce-02-amdgpu-clean", "ce-03-xp-clean", "ce-04-amdgpu-killed"):
        assert tag in out.stdout, "%s printed by the dry run" % tag
    assert "powerdown" in out.stdout or "state guest" in out.stdout, out.stdout[-400:]


def test_the_order_generator_is_deterministic_and_counts_twenty(tmp_path):
    import subprocess
    a = tmp_path / "a"
    b = tmp_path / "b"
    for d in (a, b):
        out = subprocess.run(["python3", str(ORDER), str(d), "20261213"],
                             cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr[-400:]
    assert (a / "order.tsv").read_bytes() == (b / "order.tsv").read_bytes(), \
        "the same seed produces the same order"
    lines = (a / "order.tsv").read_text().splitlines()
    assert len(lines) == 80, "eighty rows"
    cells = {}
    for ln in lines:
        f = ln.split("-")
        cells["-".join(f[2:4])] = cells.get("-".join(f[2:4]), 0) + 1
    assert cells == {"amdgpu-clean": 20, "amdgpu-killed": 20,
                     "xp-clean": 20, "xp-killed": 20}, cells


def test_the_order_generator_refuses_to_reshuffle(tmp_path):
    import subprocess
    out = subprocess.run(["python3", str(ORDER), str(tmp_path), "20261213"],
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0
    out = subprocess.run(["python3", str(ORDER), str(tmp_path), "999"],
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode != 0, "a second run must not overwrite the fixed order"
