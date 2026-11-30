"""check-init-divergence.py on synthetic records: quotes resolve, the delta is testable.

The fixtures are written here and stand in for no hardware run (plan/0011#find-the-first-divergence).
"""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
CHECK = RIG / "check-init-divergence.py"

EVIDENCE = {
    "host-amdgpu-control.txt": "journal amdgpu 0000:02:00.0: ring gfx test failed (-110)\n",
    "host-cp-control.txt": "[drm] ib test on ring 1 succeeded in 0 usecs\n",
    "linux-reference-amdgpu-baseline.txt": "guest dmesg amdgpu 0000:00:04.0: ring gfx test failed (-110)\n",
}

GOOD = """divergence ring-test
host-amdgpu ring gfx test failed (-110)
guest ring gfx test failed (-110)
host-radeon ib test on ring 1 succeeded in 0 usecs
hypothesis the SMC is stopped at amdgpu's ring test
delta start the SMC and leave it running through the ring test
"""


def setup(tmp_path):
    evidence = tmp_path / "work/evidence"
    evidence.mkdir(parents=True)
    for name, text in EVIDENCE.items():
        (evidence / name).write_text(text)
    record = tmp_path / "record.md"
    record.write_text(GOOD)
    return record


def run(record, root):
    return subprocess.run([sys.executable, str(CHECK), str(record), "--root", str(root)],
                          capture_output=True, text=True)


def test_a_complete_record_passes(tmp_path):
    r = run(setup(tmp_path), tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ok: the first divergence is named" in r.stdout


def test_a_quote_the_evidence_lacks_fails(tmp_path):
    record = setup(tmp_path)
    record.write_text(record.read_text().replace("ib test on ring 1 succeeded in 0 usecs", "ib test on ring 0 succeeded"))
    r = run(record, tmp_path)
    assert r.returncode == 1
    assert "not in its evidence" in r.stdout


def test_a_record_without_a_delta_fails(tmp_path):
    record = setup(tmp_path)
    record.write_text("\n".join(l for l in record.read_text().splitlines() if not l.startswith("delta ")) + "\n")
    r = run(record, tmp_path)
    assert r.returncode == 1
    assert "no delta line" in r.stdout


def test_a_delta_that_names_no_smc_change_fails(tmp_path):
    record = setup(tmp_path)
    record.write_text(record.read_text().replace("start the SMC and leave it running", "try another topology"))
    r = run(record, tmp_path)
    assert r.returncode == 1
    assert "does not name the testable change" in r.stdout


def test_usage_without_a_record(tmp_path):
    r = subprocess.run([sys.executable, str(CHECK)], capture_output=True, text=True)
    assert r.returncode == 2
    assert "usage:" in r.stderr
