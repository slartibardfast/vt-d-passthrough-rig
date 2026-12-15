"""A gate run refuses while a guest is alive (plan/0012/REMEDIATION.md decision 6).

The rule failed three times and once more by hand on 2026-12-15, so it is mechanical: the wrapper
asks guest-running.sh's live-process check before invoking `host-lifecycle software --check`. A
stubbed checker and a stubbed host-lifecycle prove the refusal and the forward, with no hardware.
"""
import os
import stat
import subprocess
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
WRAPPER = RIG / "software-check-no-guest.sh"


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def run(tmp_path, guest_rc):
    checker = stub(tmp_path / "checker.sh", "exit %d\n" % guest_rc)
    called = tmp_path / "called"
    hl = stub(tmp_path / "host-lifecycle.sh", 'printf "%%s\\n" "$*" >> %s\nexit 0\n' % called)
    env = dict(os.environ, GUEST_CHECKER=str(checker), HOST_LIFECYCLE=str(hl))
    r = subprocess.run(["bash", str(WRAPPER), str(tmp_path / "host")],
                       capture_output=True, text=True, env=env)
    return r, called


def test_a_live_guest_refuses_and_the_gate_never_runs(tmp_path):
    r, called = run(tmp_path, 0)
    assert r.returncode != 0
    assert "guest" in (r.stdout + r.stderr).lower()
    assert not called.exists(), "host-lifecycle was invoked while a guest was alive"


def test_no_guest_forwards_to_the_gate(tmp_path):
    r, called = run(tmp_path, 1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert called.exists()
    args = called.read_text()
    assert "software --check" in args
    assert str(tmp_path / "host") in args
