"""Evidence sealed at guest end (plan/0013#evidence-sealed-at-guest-end).

A boot's live-written files can still change after the guest ends, so the runner seals them into
<run>/sealed/ with sealed/SHA256SUMS and the row judge reads only the sealed copy. A judge given
an unsealed run refuses it with a named reason; only the explicit --legacy flag reads unsealed
recorded rows, and the verdict names it (legacy-unsealed).

The runner wiring is exercised with a staged ladder (a fake boot that builds a run directory and
exits, a fake guard that prints its armed line, a PATH date stub inside the window) under
PRINT_ONLY=1, the same shape as tests/test_guard_process_group.py. Nothing here touches work/.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
SEAL = RIG / "seal_evidence.py"
JUDGE = RIG / "attribution-row-judge.py"
LADDER = RIG / "attribution-ladder.sh"
CE_RUN = RIG / "ce-run.sh"

ARMED = "armed: power limit 216 W, pair 2 (0x210/0x214), thresholds 90/95 C\n"
PASS_LOG = ["Loaded driver \\SystemRoot\\system32\\DRIVERS\\mouhid.sys",
            "Loaded driver \\??\\D:\\drv\\ati2mtag.sys",
            "Did not load driver \\SystemRoot\\system32\\DRIVERS\\ipnat.sys"]
FAULT_KDC = (
    "[13:20:50] PRINT '\\n*** Fatal System Error: 0x00000050\\n"
    "                       (0xFFFFFADFAB7C3000,0x0000000000000008,0xFFFFFADFAB7C3000,"
    "0x0000000000000000)\\n\\n'\n"
    "[13:20:50] PRINT 'pDriver at fault: \\r\\n***  ati2mtag.sys - Address FFFFFADFAB7C3000 "
    "base at FFFFFADFAAF47000, DateStamp 52c905a5\\r\\n.\\n'\n"
)

FAKE_DATE = """\
#!/usr/bin/env bash
if [ "$1" = "-u" ] && [ "$2" = "+%H" ]; then echo 13; exit 0; fi
exec /usr/bin/date "$@"
"""

FAKE_BOOT = """\
#!/usr/bin/env bash
# A fake boot that builds a run directory the way run-experiment.sh does, then exits.
name=""
while [ $# -gt 0 ]; do
  case "$1" in
    --name) name=$2; shift 2;;
    *) shift;;
  esac
done
run="$ATTR_RUNS/$name-fake-$$"
mkdir -p "$run/evidence/WINDOWS" "$run/hw-state"
printf '{"name":"%s","outcome":"measured-shutdown","timeout_seconds":600}\\n' "$name" > "$run/run.json"
printf '' > "$run/kdc-live.log"
printf 'hw state sample\\n' > "$run/hw-state/hold.txt"
printf '{"before": 1}\\n' > "$run/intx-before.json"
python3 - "$run/evidence/WINDOWS/ntbtlog.txt" <<'PY'
import sys
text = "\\r\\n".join(["Loaded driver \\\\SystemRoot\\\\system32\\\\DRIVERS\\\\mouhid.sys",
                     "Loaded driver \\\\??\\\\D:\\\\drv\\\\ati2mtag.sys",
                     "Did not load driver \\\\SystemRoot\\\\system32\\\\DRIVERS\\\\ipnat.sys"]) + "\\r\\n"
open(sys.argv[1], "wb").write(text.encode("utf-16-le"))
PY
mkdir -p "$run/feed"
printf '{"frame": 1}\\n' > "$run/feed/feed.jsonl"
printf 'png-feed\\n' > "$run/feed/feed-120000.png"
printf 'png-frame\\n' > "$run/feed/frame-120000.png"
printf 'png-snap\\n' > "$run/snapshot-feed-120000.png"
sleep 2
echo "boot-end t=$(date +%s.%N)"
exit 0
"""

FAKE_GUARD = """\
#!/usr/bin/env python3
import time
print("armed: fake guard pid=%d" % __import__("os").getpid(), flush=True)
for _ in range(120):
    time.sleep(1)
    print("beat: fake guard pid=%d" % __import__("os").getpid(), flush=True)
"""


def sha256_file(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def bootlog_lines(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-16-le"))


def make_run(tmp_path, name="run-1", kdc="", guard_text=ARMED):
    run_dir = tmp_path / "runs" / name
    (run_dir / "evidence" / "WINDOWS").mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"name": name, "outcome": "measured-shutdown",
                                                  "timeout_seconds": 600}))
    (run_dir / "kdc-live.log").write_text(kdc)
    bootlog_lines(run_dir / "evidence" / "WINDOWS" / "ntbtlog.txt", PASS_LOG)
    (run_dir / "hw-state").mkdir()
    (run_dir / "hw-state" / "hold.txt").write_text("hold\n")
    (run_dir / "intx-before.json").write_text('{"before": 1}\n')
    guard = tmp_path / ("%s.guard.log" % name)
    guard.write_text(guard_text)
    return run_dir, guard


def seal(run_dir, guard_log=None, extras=()):
    cmd = [sys.executable, str(SEAL), str(run_dir)]
    if guard_log is not None:
        cmd += ["--guard-log", str(guard_log)]
    for e in extras:
        cmd += ["--extra", str(e)]
    return subprocess.run(cmd, capture_output=True, text=True)


def judge_cli(run_dir, legacy=False):
    cmd = [sys.executable, str(JUDGE), str(run_dir)]
    if legacy:
        cmd += ["--legacy"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    doc = json.loads(r.stdout) if r.stdout.strip() else None
    return r, doc


def test_seal_copies_the_census_and_writes_a_verifiable_manifest(tmp_path):
    run_dir, guard = make_run(tmp_path)
    (run_dir / "intx-60s.json").write_text('{"sixty": 1}\n')
    (run_dir / "feed").mkdir()
    (run_dir / "feed" / "feed.jsonl").write_text('{"frame": 1}\n')
    (run_dir / "feed" / "feed-120000.png").write_bytes(b"png-feed")
    (run_dir / "feed" / "frame-120000.png").write_bytes(b"png-frame")
    (run_dir / "feed" / "ready").write_text("2026-12-16T00:00:00Z\n")
    (run_dir / "snapshot-feed-120000.png").write_bytes(b"png-snap")
    row_log = tmp_path / "row-1.log"
    row_log.write_text("launcher stdout\n")
    r = seal(run_dir, guard_log=guard, extras=[row_log])
    assert r.returncode == 0, r.stderr
    sealed = run_dir / "sealed"
    for rel in ("run.json", "kdc-live.log", "evidence/WINDOWS/ntbtlog.txt",
                "hw-state/hold.txt", "intx-before.json", "intx-60s.json",
                "feed/feed.jsonl", "feed/feed-120000.png", "feed/frame-120000.png",
                "feed/ready", "snapshot-feed-120000.png"):
        assert (sealed / rel).read_bytes() == (run_dir / rel).read_bytes(), rel
    assert (sealed / "guard.log").read_text() == ARMED
    assert (sealed / "row-1.log").read_text() == "launcher stdout\n"

    manifest = (sealed / "SHA256SUMS").read_text().splitlines()
    assert re.match(r"^# sealed \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", manifest[0]), manifest[0]
    # The guard log is first in the manifest, as the task asks.
    assert manifest[1].endswith("  guard.log"), manifest[1]
    body = {l.split("  ", 1)[1]: l.split("  ", 1)[0] for l in manifest[1:]}
    assert body["kdc-live.log"] == sha256_file(run_dir / "kdc-live.log")
    # sha256sum -c reads the manifest as written.
    chk = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=sealed,
                         capture_output=True, text=True)
    assert chk.returncode == 0, chk.stdout + chk.stderr

    assert subprocess.run([sys.executable, str(SEAL), "--verify", str(run_dir)]
                          ).returncode == 0
    (sealed / "kdc-live.log").write_text("tampered\n")
    v = subprocess.run([sys.executable, str(SEAL), "--verify", str(run_dir)],
                       capture_output=True, text=True)
    assert v.returncode == 1 and "drift: kdc-live.log" in v.stdout, v.stdout


def test_seal_refuses_to_overwrite_an_existing_seal(tmp_path):
    run_dir, guard = make_run(tmp_path)
    assert seal(run_dir, guard_log=guard).returncode == 0
    again = seal(run_dir, guard_log=guard)
    assert again.returncode == 2
    assert "refusing to re-seal" in again.stderr


def test_an_extra_whose_name_collides_is_refused_with_no_partial_seal(tmp_path):
    run_dir, guard = make_run(tmp_path)
    impostor = tmp_path / "run.json"
    impostor.write_text("not the run's run.json\n")
    r = seal(run_dir, guard_log=guard, extras=[impostor])
    assert r.returncode == 2
    assert "collides" in r.stderr, r.stderr
    assert not (run_dir / "sealed").exists(), "a failed seal left a partial sealed/ behind"


def test_judge_reads_the_sealed_bytes_not_the_live_file(tmp_path):
    run_dir, guard = make_run(tmp_path)
    assert seal(run_dir, guard_log=guard).returncode == 0
    # Everything live is mutated after the seal: a crash in the KD log, an empty boot log, a
    # guard log that never armed. None of it may reach the verdict.
    (run_dir / "kdc-live.log").write_text(FAULT_KDC)
    bootlog_lines(run_dir / "evidence" / "WINDOWS" / "ntbtlog.txt", ["Loaded driver x"])
    (run_dir / "evidence" / "WINDOWS" / "ntbtlog.txt").write_text("")
    guard.write_text("refused: the SMC clock is off\n")
    r, doc = judge_cli(run_dir)
    assert doc["outcome"] == "PASS", r.stdout
    assert "judged-sealed" in doc["flags"]
    assert doc["sealed"] and doc["sealed"]["time"], doc["sealed"]
    assert r.returncode == 0


def test_judge_refuses_an_unsealed_run_and_never_reads_the_live_file(tmp_path):
    run_dir, guard = make_run(tmp_path)
    # A live crash in an unsealed run must not even be read: the refusal comes first.
    (run_dir / "kdc-live.log").write_text(FAULT_KDC)
    r, doc = judge_cli(run_dir)
    assert r.returncode == 1
    assert doc["outcome"] == "UNJUDGED"
    assert "refused-unsealed" in doc["flags"]
    assert "seal_evidence.py" in doc["reason"] and "--legacy" in doc["reason"], doc["reason"]
    assert doc["sealed"] is None


def test_legacy_reads_an_unsealed_run_and_the_verdict_names_it(tmp_path):
    run_dir, guard = make_run(tmp_path)
    assert seal(run_dir, guard_log=guard).returncode == 0
    # The legacy flag reads the live files even when a sealed copy exists, and says so.
    (run_dir / "kdc-live.log").write_text(FAULT_KDC)
    r, doc = judge_cli(run_dir, legacy=True)
    assert doc["outcome"] == "INVALID", "legacy must read the live file"
    assert "legacy-unsealed" in doc["flags"]
    assert doc["sealed"] is None


def test_ce_run_seals_its_judged_run():
    assert "seal_evidence.py" in CE_RUN.read_text(), \
        "ce-run.sh no longer seals its judged run (plan/0013#evidence-sealed-at-guest-end)"


def stage_ladder(tmp_path, seal_text=None, judge_text=None):
    """A staged rig tree: the ladder copy, a fake boot, a fake guard, a fake date, optionally a
    failing seal_evidence.py and a judge recorder. Nothing here touches the real rig."""
    rig = tmp_path / "rig"
    rig.mkdir()
    files = [("run-experiment.sh", FAKE_BOOT), ("sensor-guard.py", FAKE_GUARD),
             ("attribution-ladder.sh", LADDER.read_text()),
             ("seal_evidence.py", seal_text if seal_text is not None else SEAL.read_text())]
    if judge_text is not None:
        files.append(("attribution-row-judge.py", judge_text))
    for name, text in files:
        p = rig / name
        p.write_text(text)
        p.chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "date").write_text(FAKE_DATE)
    (bin_ / "date").chmod(0o755)
    runs, evidence = tmp_path / "runs", tmp_path / "evidence"
    runs.mkdir()
    evidence.mkdir()
    (tmp_path / "channels").mkdir()
    order = tmp_path / "order.tsv"
    order.write_text("row\tarm\tin_arm\n1\tbare\t0\n")
    env = dict(os.environ,
               PATH="%s:%s" % (bin_, os.environ["PATH"]),
               ATTR_ORDER=str(order), ATTR_RUNS=str(runs), ATTR_EVIDENCE=str(evidence),
               ATTR_CHANNELS=str(tmp_path / "channels"),
               ATTR_GOLDEN=str(tmp_path / "golden.qcow2"),
               ATTR_PYTHON=sys.executable,
               PRINT_ONLY="1")
    return rig, runs, evidence, env


def test_ladder_seals_the_row_at_guest_end(tmp_path):
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        pytest.skip("passwordless sudo is not available to this user; the guard cannot be "
                    "run as the ladder runs it")
    rig, runs, evidence, env = stage_ladder(tmp_path)
    proc = subprocess.run(["bash", str(rig / "attribution-ladder.sh"), "1"],
                          env=env, capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "row 1 done (launcher exit 0)" in proc.stdout, proc.stdout
    run_dirs = [p for p in runs.iterdir() if p.is_dir() and p.name.startswith("attr-r1-bare-")]
    assert len(run_dirs) == 1, list(runs.iterdir())
    run_dir = run_dirs[0]
    sealed = run_dir / "sealed"
    assert (sealed / "SHA256SUMS").exists(), "the ladder sealed no copy of the run"
    for rel in ("run.json", "kdc-live.log", "evidence/WINDOWS/ntbtlog.txt",
                "hw-state/hold.txt", "intx-before.json", "guard.log", "row-1.log",
                "feed/feed.jsonl", "feed/feed-120000.png", "feed/frame-120000.png",
                "snapshot-feed-120000.png"):
        assert (sealed / rel).exists(), "missing from the seal: %s" % rel
    assert "armed:" in (sealed / "guard.log").read_text()
    assert subprocess.run([sys.executable, str(SEAL), "--verify", str(run_dir)]).returncode == 0

    # The freshly sealed run grades PASS from its sealed copy without the legacy flag.
    r = subprocess.run([sys.executable, str(JUDGE), str(run_dir)],
                       capture_output=True, text=True)
    doc = json.loads(r.stdout)
    assert doc["outcome"] == "PASS", r.stdout
    assert "judged-sealed" in doc["flags"]


JUDGE_RECORDER = """\
#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_JUDGE_ARGV"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
print(json.dumps({"outcome": "UNJUDGED", "reason": "staged refusal"}))
sys.exit(1)
"""

FAILING_SEAL = """\
#!/usr/bin/env python3
import sys
print("refused: staged seal failure", file=sys.stderr)
sys.exit(2)
"""


def test_ladder_marks_a_failed_seal_unsealed_and_row_outcome_gives_no_legacy(tmp_path):
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        pytest.skip("passwordless sudo is not available to this user; the guard cannot be "
                    "run as the ladder runs it")
    argv_log = tmp_path / "judge-argv.txt"
    rig, runs, evidence, env = stage_ladder(tmp_path, seal_text=FAILING_SEAL,
                                            judge_text=JUDGE_RECORDER)
    env["FAKE_JUDGE_ARGV"] = str(argv_log)
    p1 = subprocess.run(["bash", str(rig / "attribution-ladder.sh"), "1"],
                        env=env, capture_output=True, text=True, timeout=90)
    assert p1.returncode == 0, p1.stdout + p1.stderr
    assert "marked UNSEALED" in p1.stderr, p1.stderr
    run_dirs = [p for p in runs.iterdir() if p.is_dir() and p.name.startswith("attr-r1-bare-")]
    assert len(run_dirs) == 1
    assert (run_dirs[0] / "UNSEALED").exists()
    assert not (run_dirs[0] / "sealed").exists()

    # A second invocation grades the existing unsealed run: the UNSEALED marker forbids the
    # legacy exemption, so the judge is invoked without --legacy and refuses.
    p2 = subprocess.run(["bash", str(rig / "attribution-ladder.sh"), "1"],
                        env=env, capture_output=True, text=True, timeout=90)
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert argv_log.exists(), "the judge was never invoked on the existing run"
    for line in argv_log.read_text().splitlines():
        assert "--legacy" not in line, line
    assert "re-running it" in p2.stdout, p2.stdout
