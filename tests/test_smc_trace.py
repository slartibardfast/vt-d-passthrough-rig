"""The SMC access trace rides the launcher, writes only (plan/0012, approved 2026-12-13).

The approved witness is a passive QEMU `vfio_region_write` trace on BAR5 0x200/0x204 during
one normal boot. The wait loops poll the data port, so the read event would write a line per
poll and flood the file at the poll rate; the trace records writes only, and the index write
still names the frame the driver was in. This test reads the scripts as text, because the
fault is structural and a boot is the only other way to see it.
"""
from pathlib import Path

import subprocess
import os

ROOT = Path(__file__).resolve().parent.parent
DRIVER = ROOT / "run-driver.sh"
EXPERIMENT = ROOT / "run-experiment.sh"


def test_the_trace_extends_the_argv_only_when_the_flag_is_set():
    """The -trace argument is appended under a non-empty SMC_TRACE, before PRINT_ONLY exits."""
    src = DRIVER.read_text()
    assert 'if [ -n "${SMC_TRACE:-}" ]; then' in src, "the flag guard is missing"
    trace = src.index('if [ -n "${SMC_TRACE:-}" ]; then')
    print_only = src.index('if [ -n "${PRINT_ONLY:-}" ]')
    assert trace < print_only, "the trace must extend the argv before a dry run prints it"
    assert src.count("enable=vfio_region_write") == 1, "the write event is named once"
    assert 'file=$SMC_TRACE' in src, "the trace must name the file the run carries"


def test_the_trace_never_enables_the_read_event():
    """One line per poll would flood the file at the spin arm's rate; writes only."""
    assert "enable=vfio_region_read" not in DRIVER.read_text()


# Every PRINT_ONLY invocation carries PRINT_ONLY=1: without it the driver would launch a
# real guest. That lesson is why the constant sits here once and both tests use it (the
# 2026-12-13 unplanned guest). The disks it names are fresh tmp files, not the shared
# originals: the guard L added after that incident would rightly refuse the golden and the
# channel as boot disks, even in a dry run.


def _print_only_env(tmp_path, smc_trace=None):
    env = dict(os.environ)
    work = tmp_path / "disk.img"
    channel = tmp_path / "channel.img"
    work.write_bytes(b"")
    channel.write_bytes(b"")
    env.update({"PRINT_ONLY": "1", "WORK": str(work), "CHANNEL": str(channel)})
    if smc_trace is not None:
        env["SMC_TRACE"] = str(smc_trace)
    return env


def test_print_only_carries_the_trace_arg_and_writes_nothing(tmp_path):
    """A dry run shows the trace argument and leaves the trace file untouched."""
    trace = tmp_path / "trace.log"
    p = subprocess.run(["bash", str(DRIVER)], capture_output=True, text=True,
                       env=_print_only_env(tmp_path, smc_trace=trace))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "-trace enable=vfio_region_write" in p.stdout
    assert str(trace) in p.stdout
    assert not trace.exists(), "PRINT_ONLY must not write the trace file"


def test_print_only_without_the_flag_prints_no_trace(tmp_path):
    trace = tmp_path / "trace.log"
    p = subprocess.run(["bash", str(DRIVER)], capture_output=True, text=True,
                       env=dict(_print_only_env(tmp_path), SMC_TRACE=""))
    assert p.returncode == 0, p.stdout + p.stderr
    assert "enable=vfio_region_write" not in p.stdout
    assert not trace.exists()


def test_the_launcher_passes_the_run_trace_through_the_prefix():
    """The run's trace file rides the boot prefix, named by the run directory, empty when off."""
    lines = EXPERIMENT.read_text().splitlines()
    prefix = max(i for i, l in enumerate(lines) if l.startswith('KD_SOCK="$KD_SOCK"'))
    boot = next(i for i, l in enumerate(lines)
                if '"$RIG/start-boot-detached.sh"' in l and not l.lstrip().startswith("#"))
    joined = "\n".join(lines[prefix:boot + 1])
    assert 'SMC_TRACE="$SMC_TRACE_RUN"' in joined, "the trace assignment rides the boot prefix"
    assert boot > prefix, "the boot command follows the prefix it opens"
    for l in lines[prefix:boot]:
        assert l.rstrip().endswith("\\"), "a prefix line must continue the prefix: %r" % l
    trace_index = joined.index('SMC_TRACE="$SMC_TRACE_RUN"')
    launcher_index = joined.index('"$RIG/start-boot-detached.sh"')
    assert trace_index < launcher_index, "the assignment precedes its command"
    mapping = [l for l in lines if 'SMC_TRACE_RUN="$RUN/vfio-trace.log"' in l]
    assert mapping, "the trace file must be named inside the run directory"


def test_the_opt_in_is_an_option_named_smc_trace():
    src = EXPERIMENT.read_text()
    assert "--smc-trace) SMC_TRACE=1; shift;;" in src, "the option gates the trace, one boot at a time"
