"""The host-session checker and the reset-proof checker (plan/0011)."""
import importlib.util
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent


def run(script, *args):
    return subprocess.run([sys.executable, str(RIG / script), *map(str, args)],
                          capture_output=True, text=True)


def test_launches_before_counts_only_runs_that_reached_the_card(tmp_path):
    spec = importlib.util.spec_from_file_location("chs", RIG / "check-host-session.py")
    chs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chs)
    import datetime
    t0 = datetime.datetime(2026, 11, 30, 23, 44, 39)
    stamps = ["20261201T000100Z", "20261201T000200Z", "20261201T000300Z", "20261201T000400Z"]
    for s in stamps:
        d = tmp_path / ("linux-reference-" + s)
        d.mkdir()
        (d / "qemu-stdout.log").write_text("qemu-system-x86_64: unknown property" if s.endswith("0100Z") else "")
    when = datetime.datetime.strptime(stamps[-1], "%Y%m%dT%H%M%SZ")
    assert chs.launches_before(when, t0, tmp_path) == 2


def test_session_falls_between_the_boot_timestamps():
    spec = importlib.util.spec_from_file_location("chs", RIG / "check-host-session.py")
    chs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chs)
    import datetime
    boots = ["-1 6f7a Tue 2026-11-30 23:44:39 UTC Wed 2026-12-02 10:00:00 UTC"]
    assert chs.host_session(datetime.datetime(2026, 12, 1), boots)[0].year == 2026
    assert chs.host_session(datetime.datetime(2026, 11, 1), boots)[0] is None


def reset_evidence(tmp_path, write, first, guest):
    text = ["run linux-reference-20261202T100000Z", write,
            "trace vfio_quirk_ati_bonaire_reset_recovered radeon290x first=%s usec=40" % first]
    text += ["guest dmesg [   4.0] amdgpu: ring gfx test failed (-110)."] if guest == "ring-failed" else []
    text += ["guest dmesg [   9.0] amdgpu 0000:04:00.0: amdgpu: Initialized amdgpu."] if guest == "ring-passed" else []
    p = tmp_path / "reset.txt"
    p.write_text("\n".join(text) + "\n")
    return p


def reference(tmp_path, guest):
    p = tmp_path / "ref.txt"
    p.write_text("guest dmesg [   4.0] amdgpu: ring gfx test failed (-110).\n" if guest == "ring-failed" else "")
    return p


WRITE = "trace vfio_quirk_ati_bonaire_reset_write radeon290x reset ret=4 errno=0"


def test_reset_proves_when_the_card_entered_reset_and_the_stage_matches(tmp_path):
    r = run("check-reset-proof.py", reset_evidence(tmp_path, WRITE, "0xffffffff", "ring-failed"),
            reference(tmp_path, "ring-failed"))
    assert r.returncode == 0, r.stdout


def test_reset_fails_when_the_first_read_was_valid(tmp_path):
    r = run("check-reset-proof.py", reset_evidence(tmp_path, WRITE, "0x40000000", "ring-failed"),
            reference(tmp_path, "ring-failed"))
    assert r.returncode == 1 and "did not enter reset" in r.stdout


def test_reset_fails_when_the_write_did_not_reach_the_card(tmp_path):
    r = run("check-reset-proof.py",
            reset_evidence(tmp_path, "trace vfio_quirk_ati_bonaire_reset_write radeon290x reset ret=-1 errno=13",
                           "0xffffffff", "ring-failed"),
            reference(tmp_path, "ring-failed"))
    assert r.returncode == 1 and "did not reach" in r.stdout


def test_reset_fails_when_the_stage_differs(tmp_path):
    r = run("check-reset-proof.py", reset_evidence(tmp_path, WRITE, "0xffffffff", "no-guest"),
            reference(tmp_path, "ring-failed"))
    assert r.returncode == 1 and "another stage" in r.stdout
