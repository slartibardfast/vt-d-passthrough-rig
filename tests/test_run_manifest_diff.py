"""The manifest diff's rules, tested on records shaped like the three it was written for.

On 2026-12-08 a sentence in the plan said the pre-start reset was the difference between one boot and
two others. The records said otherwise: neither of the two had had a reset written, and the one had
booted another channel. The tool exists so that such a sentence is checked against every field of the
run record, and these tests pin what it prints.
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("run_manifest_diff", (RIG / "run-manifest-diff.py").as_posix())
rd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rd)

# The measured first twelve characters of each digest; the rest is padding to the length of a sha256.
GOLDEN = "28500c8389bf" + "0" * 52
DLL = "90cfb9af7061" + "0" * 52
HOOK_OLD = "caec85f19121" + "1" * 52
HOOK_NEW = "6831a72d458e" + "2" * 52


def record(tmp_path, name, **fields):
    run = tmp_path / name
    run.mkdir()
    base = {"golden_sha256": GOLDEN, "display_dll_sha256": DLL, "display_dll": "ati2dvag.dll",
            "channel": "/x/%s/gpudrv.img" % name, "name": name, "nonce": name + "-nonce",
            "created": "2026-12-08T00:00:%02dZ" % len(name), "lived_seconds": 600,
            "outcome": "measured-shutdown"}
    (run / "run.json").write_text(json.dumps(dict(base, **fields)))
    return run


def test_the_fields_a_display_question_is_decided_by_come_first(tmp_path):
    older = record(tmp_path, "older", channel_source="combined.img", channel_sha256="279adf9f",
                   startup_hook_sha256=HOOK_OLD, timeout_seconds=1500)
    newer = record(tmp_path, "newer", channel_source="gpudrv.img", channel_sha256="9e9d15a0",
                   startup_hook_sha256=HOOK_NEW, timeout_seconds=600)
    rows = rd.diff([rd.load(older), rd.load(newer)])
    fields = [f for f, _, _ in rows]
    assert fields[:3] == ["golden_sha256", "display_dll_sha256", "channel"], fields
    assert "channel_sha256" in fields and "startup_hook_sha256" in fields


def test_what_is_the_same_is_said_to_be_the_same_and_what_differs_names_each_run(tmp_path):
    older = record(tmp_path, "older", channel_source="combined.img", channel_sha256="a" * 64)
    newer = record(tmp_path, "newer", channel_source="gpudrv.img", channel_sha256="b" * 64)
    rows = dict((f, (same, values)) for f, same, values in rd.diff([rd.load(older), rd.load(newer)]))
    assert rows["golden_sha256"] == (True, [GOLDEN[:12]] * 2), "the same value, once per run"
    same, values = rows["channel_sha256"]
    assert same is False and values == ["a" * 12, "b" * 12], "each run's own value, in the order given"


def test_a_field_only_one_record_carries_is_a_difference_and_not_a_crash(tmp_path):
    older = record(tmp_path, "older")
    newer = record(tmp_path, "newer", overlay_edit="console-claim-overlay.py")
    rows = dict((f, values) for f, _, values in rd.diff([rd.load(older), rd.load(newer)]))
    assert rows["overlay_edit"] == ["<absent>", "console-claim-overlay.py"]


def test_a_difference_outside_the_first_list_is_still_listed(tmp_path):
    older = record(tmp_path, "older", lived_seconds=540)
    newer = record(tmp_path, "newer", lived_seconds=600)
    fields = [f for f, _, _ in rd.diff([rd.load(older), rd.load(newer)])]
    assert "lived_seconds" in fields


def test_the_same_boot_input_from_two_directories_is_not_a_difference(tmp_path):
    """Every run directory holds its own copy of the channel; that is not two channels."""
    older = record(tmp_path, "older")
    newer = record(tmp_path, "newer")
    rows = dict((f, same) for f, same, _ in rd.diff([rd.load(older), rd.load(newer)]))
    assert rows["channel"] is True
    assert "name" not in rows and "created" not in rows, "a run's own name and time are not boot inputs"


def test_a_key_that_is_the_same_everywhere_is_quiet_unless_it_is_read_first(tmp_path):
    older = record(tmp_path, "older")
    newer = record(tmp_path, "newer")
    fields = [f for f, _, _ in rd.diff([rd.load(older), rd.load(newer)])]
    assert "outcome" not in fields and "golden_sha256" in fields


def test_the_command_prints_the_table_and_refuses_a_record_it_cannot_read(tmp_path):
    older = record(tmp_path, "older", channel_source="combined.img", channel_sha256="a" * 64)
    newer = record(tmp_path, "newer", channel_source="gpudrv.img", channel_sha256="b" * 64)
    tool = str(RIG / "run-manifest-diff.py")
    got = subprocess.run([sys.executable, tool, str(older), str(newer)], capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    assert "same  golden_sha256" in got.stdout and "DIFF  channel_source" in got.stdout
    assert "older=combined.img | newer=gpudrv.img" in got.stdout, got.stdout
    missing = subprocess.run([sys.executable, tool, str(tmp_path / "never-ran")],
                             capture_output=True, text=True)
    assert missing.returncode == 2 and "holds no run.json" in missing.stderr
