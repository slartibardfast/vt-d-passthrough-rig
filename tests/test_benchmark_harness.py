"""The benchmark harness, offline (plan/0013#the-benchmark-harness).

The unattended in-guest runner is a set of batch files the startup hook launches on the volume
it already found; it writes a fixed-format result series to the channel and raw logs beside
it, and `benchmarks/bench-judge.py` reads them. The three benchmarks are 3DMark06, FEAR's
built-in test and the rig's own GDI 2D benchmark; the commercial binaries are not in the
repository, and the manifest records that rather than inventing bytes. Installing anything onto
a golden or channel is an image write and stops for dc's word, so every check here runs against
text and synthetic fixtures only.
"""
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
BENCH = RIG / "benchmarks"
CHANNEL = RIG / "install-channel"
JUDGE = BENCH / "bench-judge.py"
MANIFEST = BENCH / "binaries.tsv"
sys.path.insert(0, str(RIG))
import channel_lint  # noqa: E402

EXPECTED_IDS = ("3dmark06", "fear", "gdi2d")


def run_judge(results, logs=None):
    cmd = [sys.executable, str(JUDGE), "--results", str(results)]
    if logs is not None:
        cmd += ["--logs", str(logs)]
    return subprocess.run(cmd, capture_output=True, text=True)


def write_series(path, lines):
    path.write_text("\r\n".join(lines) + "\r\n", newline="")
    return path


def good_series(tmp_path, logs_dir, statuses=("ran", "ran", "ran")):
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "3dmark06.log").write_text(
        "3DMark06 Score 11731 3DMarks\r\n", newline="")
    (logs_dir / "fear.log").write_text(
        "Min: 77  Avg: 137  Max: 290\r\n", newline="")
    (logs_dir / "gdi2d.log").write_text(
        "gdi2d score=4321 ops=2000 ms=462\r\n", newline="")
    ids = EXPECTED_IDS
    lines = ["bench-format=1", "bench-run-id=kd-cycle-05"]
    for bid, st in zip(ids, statuses):
        if st == "ran":
            lines.append("benchmark=%s status=ran rc=0 log=%s.log" % (bid, bid))
        else:
            lines.append("benchmark=%s status=%s" % (bid, st))
    lines.append("bench-done")
    return write_series(tmp_path / "bench-results.txt", lines), logs_dir


def test_the_manifest_lists_the_three_benchmarks_with_source_and_hash():
    rows = {}
    header = MANIFEST.read_text().splitlines()[0].split("\t")
    assert header == ["id", "executable", "source", "sha256", "status"]
    for line in MANIFEST.read_text().splitlines()[1:]:
        bid, exe, source, sha, status = line.split("\t")
        rows[bid] = (exe, source, sha, status)
    assert set(rows) == set(EXPECTED_IDS)
    for bid, (exe, source, sha, status) in rows.items():
        assert exe, "%s names no executable" % bid
        assert source, "%s names no source" % bid
        if status == "not-in-rig":
            assert sha == "-", "%s claims a hash for bytes the rig does not hold" % bid
        else:
            assert re.fullmatch(r"[0-9a-f]{64}", sha), "%s carries no sha256" % bid
    # the rig-built binary's recorded hash is the bytes that are committed
    gdi = rows["gdi2d"]
    assert gdi[3] == "built-in-rig"
    exe = BENCH / "gdi2d-bench.exe"
    if exe.is_file():
        assert hashlib.sha256(exe.read_bytes()).hexdigest() == gdi[2]
        assert (BENCH / "gdi2d-bench.c").is_file(), "the binary's source is not in the tree"


def test_the_judge_accepts_a_complete_series_and_extracts_the_scores(tmp_path):
    results, logs = good_series(tmp_path, tmp_path / "bench-logs")
    r = run_judge(results, logs)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3dmark06" in r.stdout and "11731" in r.stdout
    assert "fear" in r.stdout and "77" in r.stdout and "290" in r.stdout
    assert "gdi2d" in r.stdout and "4321" in r.stdout


def test_the_judge_names_a_missing_benchmark_and_fails(tmp_path):
    results, logs = good_series(tmp_path, tmp_path / "bench-logs",
                                statuses=("missing", "ran", "ran"))
    r = run_judge(results, logs)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "3dmark06" in r.stdout and "missing" in r.stdout


def test_the_judge_refuses_a_series_without_the_format_line(tmp_path):
    results, logs = good_series(tmp_path, tmp_path / "bench-logs")
    text = results.read_text().splitlines()
    del text[0]
    bad = write_series(tmp_path / "bad.txt", text[1:])
    r = run_judge(bad, logs)
    assert r.returncode == 2, r.stdout + r.stderr


def test_the_judge_counts_a_nonzero_rc_as_failed(tmp_path):
    results, logs = good_series(tmp_path, tmp_path / "bench-logs")
    text = results.read_text().replace("benchmark=fear status=ran rc=0",
                                       "benchmark=fear status=ran rc=1")
    bad = write_series(tmp_path / "bad.txt", text.splitlines())
    r = run_judge(bad, logs)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "fear" in r.stdout and "failed" in r.stdout


def test_the_judge_counts_an_unparseable_log_as_failed(tmp_path):
    results, logs = good_series(tmp_path, tmp_path / "bench-logs")
    (logs / "gdi2d.log").write_text("the benchmark crashed\r\n", newline="")
    r = run_judge(results, logs)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "gdi2d" in r.stdout


def test_the_judge_refuses_a_series_missing_the_done_line(tmp_path):
    results, logs = good_series(tmp_path, tmp_path / "bench-logs")
    text = [l for l in results.read_text().splitlines() if l != "bench-done"]
    bad = write_series(tmp_path / "bad.txt", text)
    r = run_judge(bad, logs)
    assert r.returncode == 2, r.stdout + r.stderr


@pytest.mark.parametrize("name", ("run-benchmarks.bat", "run-3dmark06.bat",
                                   "run-fear.bat", "run-gdi2d.bat"))
def test_runner_batch_files_are_letter_free_batch(tmp_path, name):
    text = (BENCH / name).read_text()
    assert channel_lint.offending_letters(text) == [], "%s names a boot-chosen letter" % name
    assert channel_lint.lines_that_are_not_batch(text) == [], "%s leaks prose" % name


def test_the_runner_writes_the_fixed_format_the_judge_reads():
    text = (BENCH / "run-benchmarks.bat").read_text()
    for marker in ("bench-format=1", "bench-run-id=", "bench-done",
                   "run-3dmark06.bat", "run-fear.bat", "run-gdi2d.bat"):
        assert marker in text, "%s is missing from the runner" % marker


def test_the_startup_hooks_launch_the_runner_on_the_volume_they_found():
    for hook in sorted(CHANNEL.glob("startup-hook*.bat")):
        src = hook.read_text(encoding="utf-8", errors="replace")
        assert r"bench\run-benchmarks.bat" in src, \
            "%s never starts the benchmark runner" % hook.name
        assert "%FOUND%" in src, "%s must use the volume the hook already discovered" % hook.name
        assert channel_lint.offending_letters(src) == [], \
            "%s names a boot-chosen letter" % hook.name
        assert channel_lint.lines_that_are_not_batch(src) == [], "%s leaks prose" % hook.name


def test_the_stager_maps_the_runner_and_the_rig_built_binary():
    staged = (RIG / "stage-install-channel.sh").read_text()
    for mapping in ("run-benchmarks.bat:bench/run-benchmarks.bat",
                    "run-3dmark06.bat:bench/run-3dmark06.bat",
                    "run-fear.bat:bench/run-fear.bat",
                    "run-gdi2d.bat:bench/run-gdi2d.bat",
                    "gdi2d-bench.exe:bench/gdi2d/gdi2d-bench.exe"):
        assert mapping in staged, "nothing puts %s on the volume" % mapping


def test_the_gdi2d_binary_names_no_crt(tmp_path):
    """The loader rule that killed the witness applies here too: no CRT imports."""
    objdump = shutil.which("x86_64-w64-mingw32-objdump")
    exe = BENCH / "gdi2d-bench.exe"
    if not objdump or not exe.is_file():
        pytest.skip("no committed binary or no objdump on this machine")
    out = subprocess.run([objdump, "-p", str(exe)], capture_output=True, text=True)
    names = [m.group(1).lower() for m in re.finditer(r"DLL Name:\s*(\S+)", out.stdout)]
    assert not [n for n in names if "crt" in n or "ucrt" in n], names
    assert {"gdi32.dll", "kernel32.dll", "user32.dll"} >= set(names), names


# The benchmark disk (dc, 2026-12-30): the programs run from a volume of their own, results go to the channel.

def test_the_hooks_look_for_the_runner_on_every_volume_and_give_it_time():
    """XP mounts a disk it has not seen before some seconds after the session starts."""
    for hook in sorted(CHANNEL.glob("startup-hook*.bat")):
        src = hook.read_text(encoding="utf-8", errors="replace")
        assert r"if exist %%d:\bench\run-benchmarks.bat" in src, hook.name
        assert "BENCHTRY" in src, "%s looks once only" % hook.name


def test_the_3dmark_runner_works_from_its_own_volume():
    src = (BENCH / "run-3dmark06.bat").read_text()
    assert r"%~dp03dmark06\3DMark06.exe" in src
    for option in ("-res=1280x1024", "-gtall", "-cpuall", "-nosplash", "-nosysteminfo", "-verbose"):
        assert option in src, option
    assert "KeyCode" not in src and "3DM06-" not in src, "the key stays out of the repository"


def test_the_ladder_takes_a_hold_from_its_caller():
    src = (RIG / "attribution-ladder.sh").read_text()
    assert '--hold "${ATTR_HOLD:-480}"' in src


# Boot 120 (2026-12-30) sat idle for 25 minutes behind a dialog box.

def _watch():
    import importlib.util
    spec = importlib.util.spec_from_file_location("live_watch", RIG / "live-watch.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("now,started,last,done,want", [
    (100, None, 0, False, None),                       # the guest is still starting
    (150, None, 0, False, "no workload"),
    (100, 40, 60, False, None),
    (149, 40, 60, False, None),
    (150, 40, 60, False, "silent"),                    # boot 120 would have ended here
    (1200, 40, 1199, False, None),                     # working, however long it takes
    (70, 40, 69, True, "finished"),
])
def test_the_watcher_ends_a_hold_that_does_nothing(now, started, last, done, want):
    why = _watch().decide(now, 0, started, last, done, 90, 150)
    assert (why is None) if want is None else (want in why)


def test_the_hold_ends_when_the_watcher_says_so_but_never_before_the_live_minimum():
    src = (RIG / "run-experiment.sh").read_text()
    assert '[ -s "$RUN/end-hold" ] && [ "$ELAPSED" -ge "$MIN_LIVE" ]' in src


def test_the_3dmark_score_is_read_from_its_own_line_only(tmp_path):
    """The helper's log also carries every label it saw, with times that are not scores."""
    text = "t=4 text [3DMark06 - Advanced Edition] [3DMark Score:]\r\nt=5 text [x] [SM2.0 Score:]\r\n"
    import importlib.util
    spec = importlib.util.spec_from_file_location("bench_judge", BENCH / "bench-judge.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.PARSERS["3dmark06"](text) is None
    assert m.PARSERS["3dmark06"](text + "3DMark Score: 11731 3DMarks\r\n") == {"score": 11731}


def test_the_3dmark_helper_names_no_crt_and_the_runner_uses_it():
    data = (BENCH / "drive-3dmark06.exe").read_bytes().lower()
    assert b"msvcrt" not in data and b"api-ms-win" not in data
    assert r"%~dp0drive-3dmark06.exe %LOGS%\3dmark06.log" in (BENCH / "run-3dmark06.bat").read_text()


def test_the_dump_is_on_disk_before_the_guest_is_asked_to_shut_down():
    """Boot 128 (2026-12-30) took 61 s to shut down behind the write-back of its own 3.2 GB dump."""
    src = (RIG / "run-experiment.sh").read_text()
    dump, sync = src.index("dump-guest-memory $RUN/pass-dump.elf"), src.index('sync -f "$RUN/pass-dump.elf"')
    assert dump < sync < src.index("system_powerdown >")


def test_the_watcher_can_leave_the_card_alone_while_the_driver_starts():
    """Boot 129 (2026-12-30) hung a second after the driver loaded, with the watcher reading the card."""
    src = (RIG / "live-watch.py").read_text()
    assert src.index("time.sleep(a.hands_off)") < src.index("bar = guard.open_bar()")


def _block(name):
    src = (RIG / "run-experiment.sh").read_text()
    return src[src.index("# %s:begin" % name):src.index("# %s:end" % name)]


def test_a_host_that_builds_2mb_iommu_entries_is_refused(tmp_path):
    """Boot 129 (2026-12-30) hung on a read the IOMMU blocked; intel_iommu=on,sp_off is the fix."""
    import subprocess
    cmdline = tmp_path / "cmdline"
    for text, code in (("rw intel_iommu=on iommu=pt", 4), ("rw intel_iommu=on,sp_off iommu=pt", 0)):
        cmdline.write_text(text + "\n")
        got = subprocess.run(["bash", "-c", _block("iommu-pages")], env={"PATH": "/usr/bin", "KERNEL_CMDLINE": str(cmdline)})
        assert got.returncode == code


def test_blocked_accesses_are_counted_with_the_suppressed_ones(tmp_path):
    import subprocess
    log = ("host kernel: dmar_fault: 1162 callbacks suppressed\n"
           "host kernel: DMAR: DRHD: handling fault status reg 3\n"
           "host kernel: DMAR: [DMA Read NO_PASID] Request device [0000:02:00.0] fault addr 0xb6ddc000 "
           "[fault reason 0x0c] non-zero reserved fields in PTE\n")
    (tmp_path / "log").write_text(log)
    stubs = 'amend() { echo "$@"; }; sudo() { %s; }; RUN=%s; BOOTED_AT=0\n'
    for act, want in (("cat %s/log" % tmp_path, "1163"), ("true", "0"), ("false", "unread")):
        out = subprocess.run(["bash", "-c", stubs % (act, tmp_path) + _block("iommu-faults")],
                             capture_output=True, text=True).stdout
        assert "iommu_faults=%s\n" % want in out


def test_the_shader_engines_busy_mask_is_the_busy_bits_alone():
    """GRBM_STATUS_SEn, gfx_7_2: DB_CLEAN is bit 1 and CB_CLEAN bit 2, and an idle engine reads 0x6."""
    src = (RIG / "live-watch.py").read_text()
    mask = int(re.search(r"^SE_BUSY = (0x[0-9A-F]+)", src, re.M)[1], 16)
    busy = [22, 23, 24, 25, 26, 27, 29, 30, 31]
    assert not 0x6 & mask and all(mask >> bit & 1 for bit in busy)
    assert "GRBM_STATUS_SE = (0x8014, 0x8018, 0x8038, 0x803C)" in src


def test_fears_runner_mounts_the_dvd_pair_when_staged():
    """dc's DVD pair mounts by its own name when staged beside the CD pair (runbook, 2026-12-31)."""
    src = (BENCH / "run-fear.bat").read_text()
    assert "if exist %HERE%disc\\FEAR.mds set DISC=%HERE%disc\\FEAR.mds" in src
    assert src.index("disc\\FEAR.mds set DISC") > src.index("use-mds.txt set DISC")


def test_fears_runner_installs_the_adapted_52_repack_when_staged():
    """dc's ruling (2027-01-01): the adapted DT 5.2 repack is the route; one boot installs, the next mounts."""
    src = (BENCH / "run-fear.bat").read_text()
    # the setup is the 5.2 adapted repack, staged by name on the bench disk (PROVENANCE item 11)
    assert "set SETUP52=%HERE%daemon\\DAEMONToolsPro520-0348-Adapted-Setup.exe" in src
    # it fires before the sptd check, because the setup brings its own SPTD 1.83 and dtsoftbus01
    order = [src.index(x) for x in ('if exist "%SETUP52%" if not exist "%PRO%" goto adapt52',
                                    "Services\\sptd >")]
    assert order == sorted(order)
    assert ":adapt52" in src and '"%SETUP52%" /S' in src
    assert "step=adapt52 rc=%ERRORLEVEL%" in src
    # the 5.5 branch is retired with its stripping and its direct SPTD call; nothing is patched after the fact
    assert "fear-DTPro.exe" not in src and "/VERYSILENT" not in src
    assert "uninstalldt.exe" not in src and "DTGadget32.dll" not in src
    assert src.count("SPTDinst") == 1, "the setup runs its own SPTD; only the Lite path calls the installer"
    assert "MSIMG32" not in src
    # the Pro's own CLI is DTAgent.exe; the 5.2 binary's usage text is the unspaced form:
    # -add <type> / -get_letter <type>,<n> / -mount <type>,<n>,<path>
    assert 'set AGENT=%ProgramFiles(x86)%\\DAEMON Tools Pro\\DTAgent.exe' in src
    order = [src.index(x) for x in ('SearchOrderConfig', 'SuppressNewHWUI',
                                    '"%AGENT%" -add ide', '"%AGENT%" -get_letter ide,0',
                                    '"%AGENT%" -mount ide,0,"%DISC%"')]
    assert order == sorted(order)
    assert "step=add-ide rc=%ERRORLEVEL%" in src and "step=mount-ide rc=%ERRORLEVEL%" in src
    assert "%AGENT% -add ide" not in src, "the agent path has spaces: unquoted use is the boot 150 failure"


def test_fears_runner_takes_the_emulators_steps_in_order():
    """SPTD needs a restart before the emulator installs, and the emulator before a disc can be mounted."""
    src = (BENCH / "run-fear.bat").read_text()
    order = [src.index(x) for x in ("Services\\sptd >", "if errorlevel 1 goto sptd", 'if not exist "%DT%" goto emulator',
                                    "-mount 0,%DISC%", 'press "%DTT%" Yes', "drivetype=5 and size>0", "\n%EXE% >")]
    assert order == sorted(order)
    assert "Fixed" not in src


def test_the_ladder_can_boot_without_the_kernel_debugger(tmp_path):
    import os
    import subprocess
    order = tmp_path / "order.tsv"
    order.write_text("row\tarm\tin_arm\n999\thawaii-fan\t1\n")
    for value, there in (("1", True), ("", False)):
        env = dict(os.environ, ATTR_ORDER=str(order), ATTR_RUNS=str(tmp_path), ATTR_EVIDENCE=str(tmp_path),
                   ATTR_NO_DEBUG=value, WINDOW_OPENED_BY="test")
        out = subprocess.run([str(RIG / "attribution-ladder.sh"), "1", "--dry-run"], env=env, text=True,
                             capture_output=True).stdout
        assert "row 999" in out and ("--no-debug-switch" in out) == there
