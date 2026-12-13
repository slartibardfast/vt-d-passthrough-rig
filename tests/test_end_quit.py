"""The C-E killed-arm ending (plan/0012): --end quit.

The XP killed arm of the confirmation row ends its state guests with the monitor
`quit` after a 300 s hold, no ACPI request (registered 2026-12-13). The launcher
had no such ending; the ACPI default stays the default.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENT = ROOT / "run-experiment.sh"


def test_the_launcher_parses_the_end_flag():
    src = EXPERIMENT.read_text()
    assert "--end) ENDING=${2:-}; shift 2;;" in src, "the ending is a launcher flag"


def test_an_unknown_ending_is_refused():
    src = EXPERIMENT.read_text()
    assert 'powerdown|quit)' in src, "the ending value is validated"
    assert "unknown ending" in src, "the refusal names the reason"


def test_the_default_ending_stays_the_acpi_request():
    src = EXPERIMENT.read_text()
    assert "ENDING=powerdown" in src, "powerdown remains the default"
    assert src.count("system_powerdown") >= 1, "the ACPI request is kept"
    default_branch = src[src.index('amend "end=powerdown"'):src.index("amend \"end=powerdown\"") + 300]
    assert "system_powerdown" in default_branch, "the default close is untouched"
    assert '"$RUN/powerdown.out"' in default_branch, "the ACPI witness keeps its name"


def test_the_quit_ending_sends_the_monitor_quit_without_acpi():
    src = EXPERIMENT.read_text()
    quit_at = src.index("close: ending the guest with the monitor quit")
    branch = src[quit_at:src.index('amend "end=powerdown"')]
    assert 'monq.py" quit' in branch, "the request is the monitor quit"
    assert "$RUN/quit.out" in branch, "the witness keeps the ending's own name"
    assert "system_powerdown" not in branch, "no ACPI request rides the quit ending"


def test_the_run_record_names_the_ending():
    src = EXPERIMENT.read_text()
    assert 'amend "end=quit"' in src, "the record states a quit ending"
    assert 'amend "end=powerdown"' in src, "the record states a powerdown ending"


def test_the_usage_names_the_end_flag():
    src = EXPERIMENT.read_text()
    assert "[--end powerdown|quit]" in src, "the usage line carries the flag"


def _dry_fixtures(tmp_path):
    import subprocess
    golden = tmp_path / "golden.qcow2"
    subprocess.run(["qemu-img", "create", "-f", "qcow2", str(golden), "64M"],
                   check=True, capture_output=True, timeout=60)
    channel = tmp_path / "channel.img"
    channel.write_text("")
    return golden, channel


def test_a_dry_run_accepts_the_quit_ending(tmp_path):
    import subprocess
    golden, channel = _dry_fixtures(tmp_path)
    out = subprocess.run(
        ["bash", str(EXPERIMENT),
         "--golden", str(golden), "--channel", str(channel),
         "--name", "end-quit-dryrun", "--hold", "10", "--end", "quit",
         "--dry-run"],
        cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-400:]
    assert out.stdout.count("dry run") >= 1, out.stdout[-400:]


def test_a_dry_run_refuses_an_unknown_ending(tmp_path):
    import subprocess
    golden, channel = _dry_fixtures(tmp_path)
    out = subprocess.run(
        ["bash", str(EXPERIMENT),
         "--golden", str(golden), "--channel", str(channel),
         "--name", "end-bogus-dryrun", "--hold", "10", "--end", "yolo",
         "--dry-run"],
        cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.returncode != 0, "an ending the launcher does not know must refuse"
    assert "unknown ending" in out.stderr
