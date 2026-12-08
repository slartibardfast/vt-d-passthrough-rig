r"""The overlay act that decides which display devnode PnP may open the console on.

`call/0045` records the decision and the four options it was chosen over, so this file pins the
mechanics: the editor identifies the fallback devnode by service rather than by a hardware id, refuses
anything but exactly one candidate, sets the disabled bit on that devnode's `ConfigFlags`, can undo
itself, and its check mode fails while the bit is unset, which is what makes the launcher's read-back a
gate rather than a courtesy.

The tests that edit a hive need the system Python's hivex and a collected hive, and they copy the hive
they use, so the run's evidence is never the thing being written to.
"""
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent

spec = importlib.util.spec_from_file_location("console_claim_overlay",
                                              (RIG / "console-claim-overlay.py").as_posix())
cco = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cco)

HIVE = RIG / "work" / "runs" / "console-split-20261207T140702Z" / "evidence" / "WINDOWS" \
    / "system32" / "config" / "system"

TOOL = str(RIG / "console-claim-overlay.py")
SYSTEM_PYTHON = "/usr/bin/python3"
NO_HIVEX = "reading a hive needs the system Python's hivex, not the rig venv"


def need_hive():
    if not HIVE.is_file():
        pytest.skip("the collected hive from the console split is not on this machine")


def edit(*flags):
    """The tool runs under the system interpreter, because hivex lives there and not in the venv."""
    got = subprocess.run(["sudo", "-n", SYSTEM_PYTHON, TOOL, "--hive", str(HIVE)] + list(flags),
                         capture_output=True, text=True)
    return got


@pytest.mark.skipif(cco.hivex_missing(), reason=NO_HIVEX)
def test_the_editor_names_both_display_devnodes_and_picks_the_fallback(tmp_path):
    """The refusal to guess is the safety of the tool, and naming is what a refusal owes the reader."""
    need_hive()
    got = edit("--check")
    assert "VEN_1002" in got.stdout and "ati2mtag" in got.stdout, got.stdout
    assert "VEN_1234" in got.stdout and "vga" in got.stdout, got.stdout
    assert got.returncode != 0, "the collected hive has the bit unset, so a check must fail it"
    assert "still enabled" in got.stderr, got.stderr


@pytest.mark.skipif(cco.hivex_missing(), reason=NO_HIVEX)
def test_apply_disables_the_fallback_and_the_check_passes(tmp_path):
    need_hive()
    hive = tmp_path / "system"
    shutil.copy2(HIVE, hive)
    args = ["sudo", "-n", SYSTEM_PYTHON, TOOL, "--hive", str(hive)]
    applied = subprocess.run(args + ["--apply"], capture_output=True, text=True)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "configflags=0x1" in applied.stdout, applied.stdout
    assert "VEN_1234" in applied.stdout and "VEN_1002" in applied.stdout, applied.stdout
    checked = subprocess.run(args + ["--check"], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "disabled" in checked.stdout, checked.stdout
    undone = subprocess.run(args + ["--apply", "--unset"], capture_output=True, text=True)
    assert undone.returncode == 0 and "configflags=0x0" in undone.stdout, undone.stdout + undone.stderr


@pytest.mark.skipif(cco.hivex_missing(), reason=NO_HIVEX)
def test_the_editor_refuses_to_guess_between_services(tmp_path):
    """A disabled guess is a guest with no console, so ambiguity is a refusal, and the refusal says which."""
    need_hive()
    hive = tmp_path / "system"
    shutil.copy2(HIVE, hive)
    args = ["sudo", "-n", SYSTEM_PYTHON, TOOL, "--hive", str(hive)]
    no_vendor = subprocess.run(args + ["--apply", "--vendor-service", "nosuchdrv"],
                               capture_output=True, text=True)
    assert no_vendor.returncode != 0 and "vendor adapter is not in PnP" in no_vendor.stderr, \
        no_vendor.stderr
    no_fallback = subprocess.run(args + ["--apply", "--fallback-service", "nosuchdrv"],
                                 capture_output=True, text=True)
    assert no_fallback.returncode != 0 and "no fallback to disable" in no_fallback.stderr, no_fallback.stderr
    left = subprocess.run(args + ["--check"], capture_output=True, text=True)
    assert "configflags=0x0" in left.stdout, "a refused edit must leave the hive as it found it"


def test_the_launcher_applies_the_edit_between_the_settings_and_the_boot():
    """The edit belongs to one run's overlay, so the loop runs it there and refuses a run that skipped it."""
    src = (RIG / "run-experiment.sh").read_text()
    assert "--overlay-edit" in src, "the loop has no way to apply the act call/0045 decided"
    assert 'sudo /usr/bin/python3 "$OVERLAY_EDIT" --overlay "$OVERLAY" --apply' in src, \
        "the edit must run as root against the run's own overlay, with the system hivex"
    assert "the run cannot boot an unassigned console" in src, "a refusal has to end the run"
    assert 'amend "overlay_edit=$(basename "$OVERLAY_EDIT")"' in src, \
        "the run record must say which act it applied"
