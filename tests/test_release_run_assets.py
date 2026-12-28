"""The run-asset releaser (call/0062).

When a run's graded outcome is recorded outside the run dir, its heavy artifacts — the disks,
dumps and channel images of 32 MiB and more — are released: sha256 parked in the run's
`released.tsv`, the small record kept. The tests run the tool against synthetic run dirs and a
synthetic plan root; no card, no guest, no real evidence.
"""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "release-run-assets.py"


def make_run(tmp, name, heavy_mb=40, with_record=True, heavy_name="gpudrv.img"):
    d = tmp / "runs" / name
    d.mkdir(parents=True)
    heavy = d / heavy_name
    with open(heavy, "wb") as f:
        f.truncate(heavy_mb * 1024 * 1024)
    original = hashlib.sha256(heavy.read_bytes()).hexdigest()
    if with_record:
        (d / "run.json").write_text('{"nonce": "%s"}' % name)
    (d / "kdc-live.log").write_text("log line\n")
    return d, original


def make_plan_root(tmp, *names):
    plan = tmp / "plan" / "0012-xp-miniport-start-hang"
    plan.mkdir(parents=True)
    (plan / "README.md").write_text(
        "the attribution row judged: " + ", ".join(names) + "\n")
    return tmp / "plan"


def run_tool(*args):
    return subprocess.run([sys.executable, str(TOOL), *args],
                          capture_output=True, text=True)


def test_a_gleaned_run_releases_its_heavy_files_and_keeps_the_record(tmp_path):
    d, original = make_run(tmp_path, "x1-r10-clean")
    plan = make_plan_root(tmp_path, "x1-r10-clean")
    r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", "x1-r10-clean",
                 "--plan-root", str(plan))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (d / "gpudrv.img").exists(), "the heavy disk survived the release"
    assert (d / "run.json").exists(), "the small record must stay"
    assert (d / "kdc-live.log").exists(), "the small record must stay"
    manifest = (d / "released.tsv").read_text()
    assert original in manifest and "gpudrv.img" in manifest
    # the sha in the manifest is the released bytes', so a re-derivation can be checked
    assert hashlib.sha256(b"\0" * (40 * 1024 * 1024)).hexdigest() in manifest


def test_an_ungleaned_run_is_skipped_by_name(tmp_path):
    d, _ = make_run(tmp_path, "cdb9-never-recorded")
    plan = make_plan_root(tmp_path, "x1-r10-clean")
    before = sorted(p.name for p in d.iterdir())
    r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", "cdb9-never-recorded",
                 "--plan-root", str(plan))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skipped-run" in r.stdout and "not gleaned" in r.stdout
    assert sorted(p.name for p in d.iterdir()) == before, "an ungleaned run was touched"


def test_the_keep_list_pins_a_run_even_when_gleaned(tmp_path):
    d, _ = make_run(tmp_path, "kd-cycle-03-20261213T184320Z")
    keep = tmp_path / "keep.txt"
    keep.write_text("# dc's pins\nkd-cycle-03-20261213T184320Z\n")
    plan = make_plan_root(tmp_path, "kd-cycle-03-20261213T184320Z")
    r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", "kd-cycle-03-20261213T184320Z",
                 "--plan-root", str(plan), "--keep-list", str(keep))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "kept-run" in r.stdout
    assert (d / "gpudrv.img").exists(), "a pinned run lost its heavy files"


def test_the_release_is_idempotent(tmp_path):
    d, _ = make_run(tmp_path, "x1-r10-clean")
    plan = make_plan_root(tmp_path, "x1-r10-clean")
    argv = ["--runs-root", str(tmp_path / "runs"), "--run", "x1-r10-clean",
            "--plan-root", str(plan)]
    assert run_tool(*argv).returncode == 0
    manifest = (d / "released.tsv").read_text()
    assert run_tool(*argv).returncode == 0
    assert (d / "released.tsv").read_text() == manifest, "the second pass re-released"


def test_a_run_with_no_small_record_is_refused(tmp_path):
    d, _ = make_run(tmp_path, "x1-r10-clean", with_record=False)
    (d / "kdc-live.log").unlink()
    plan = make_plan_root(tmp_path, "x1-r10-clean")
    r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", "x1-r10-clean",
                 "--plan-root", str(plan))
    assert r.returncode == 2, r.stdout + r.stderr
    assert (d / "gpudrv.img").exists(), "a record-less run was released anyway"


def test_small_files_stay_and_dry_run_changes_nothing(tmp_path):
    d, _ = make_run(tmp_path, "x1-r10-clean", heavy_mb=40)
    small = d / "smc-after.bin"
    small.write_bytes(b"\0" * (1 * 1024 * 1024))
    plan = make_plan_root(tmp_path, "x1-r10-clean")
    r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", "x1-r10-clean",
                 "--plan-root", str(plan), "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (d / "gpudrv.img").exists() and small.exists()
    assert not (d / "released.tsv").exists(), "a dry run wrote the manifest"


def test_the_real_keep_list_pins_the_emulation_dump():
    keep = (RIG / "keep-runs.txt").read_text()
    assert "kd-cycle-03-20261213T184320Z" in keep, \
        "plan/0013#emulation-seeded-from-a-dump's input must be on the keep-list"
