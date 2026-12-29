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
    """A synthetic host root: plan/<milestone>/README.md names the runs, as the real one does."""
    plan = tmp / "plan" / "0012-xp-miniport-start-hang"
    plan.mkdir(parents=True)
    (plan / "README.md").write_text(
        "the attribution row judged: " + ", ".join(names) + "\n")
    (tmp / "MEMORY.md").write_text("memory\n")
    return tmp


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


def test_the_real_keep_list_pins_the_second_hang_seed():
    keep = (RIG / "keep-runs.txt").read_text()
    assert "ce-07-amdgpu-killed-xp-20261214T011026Z" in keep, \
        "the only hang dump with the SMC read running must stay for the second emulation seed"


def glean_sources(host):
    """What the host records judgments in: plan/ and call/ markdown, and MEMORY.md."""
    parts = [p.read_text(errors="replace")
             for top in ("plan", "call") for p in (host / top).rglob("*.md")]
    if (host / "MEMORY.md").is_file():
        parts.append((host / "MEMORY.md").read_text(errors="replace"))
    return "\n".join(parts)


def test_the_default_plan_root_is_the_host_root(tmp_path):
    # The rig is software/<name>/<branch>/ under the host root, three levels up. A default one
    # level short reads software/ instead, work/ included, and finds no judgment there.
    host = RIG.parent.parent.parent
    if not ((host / "plan").is_dir() or (host / "call").is_dir()
            or (host / "MEMORY.md").is_file()):
        pytest.skip("no host root above the rig (%s): a lone clone has no plan/, call/ or "
                    "MEMORY.md" % host)
    corpus = glean_sources(host)
    name = next((p.name for p in sorted((host / "plan").iterdir())
                 if p.is_dir() and p.name in corpus), None)
    assert name, "no milestone folder's name occurs in the host's plan/, call/ or MEMORY.md"
    d, _ = make_run(tmp_path, name)
    r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", name)  # no --plan-root
    assert r.returncode == 0, r.stdout + r.stderr
    assert "released" in r.stdout and "skipped-run" not in r.stdout, r.stdout
    assert not (d / "gpudrv.img").exists(), "the default root did not find the judgment"


def test_the_glean_test_reads_plan_call_and_memory_only(tmp_path):
    host = tmp_path / "host"
    (host / "plan" / "0001-x").mkdir(parents=True)
    (host / "plan" / "0001-x" / "README.md").write_text("row three: ce-run-c\n")
    (host / "call").mkdir()
    (host / "call" / "0001-a.md").write_text("retired: ce-run-a\n")
    (host / "MEMORY.md").write_text("judged: ce-run-b\n")
    # the same run named where no judgment lives must not make it gleaned
    decoys = ["software/vt-d-passthrough-rig/main/work/runs/x/README.md",
              ".host-task-receipts", "AGENTS.md", "plan/0001-x/notes.tsv", "work/.release-log"]
    for rel in decoys:
        p = host / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ce-run-d\n")
    runs = tmp_path / "runs"
    for name in ("ce-run-a", "ce-run-b", "ce-run-c", "ce-run-d"):
        make_run(tmp_path, name)
    r = run_tool("--runs-root", str(runs), "--all", "--plan-root", str(host))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "skipped-run ce-run-d " in r.stdout, r.stdout
    for name in ("ce-run-a", "ce-run-b", "ce-run-c"):
        assert "skipped-run %s " % name not in r.stdout, r.stdout
        assert not (runs / name / "gpudrv.img").exists(), \
            "%s is recorded in a glean source and had to be released" % name
        assert (runs / name / "released.tsv").exists()
    assert (runs / "ce-run-d" / "gpudrv.img").exists(), \
        "a run named outside plan/, call/ and MEMORY.md was released"
    assert not (runs / "ce-run-d" / "released.tsv").exists()


def test_a_root_with_no_glean_source_is_refused_by_name(tmp_path):
    # A wrong root would read every run as "not gleaned" and say nothing about the root itself.
    d, _ = make_run(tmp_path, "x1-r10-clean")
    make_plan_root(tmp_path, "x1-r10-clean")
    for root in (tmp_path / "elsewhere", tmp_path / "plan"):
        r = run_tool("--runs-root", str(tmp_path / "runs"), "--run", "x1-r10-clean",
                     "--plan-root", str(root))
        assert r.returncode == 2, r.stdout + r.stderr
        assert str(root) in r.stderr and "plan/" in r.stderr and "MEMORY.md" in r.stderr, r.stderr
        assert (d / "gpudrv.img").exists(), "a refused root released a run anyway"
