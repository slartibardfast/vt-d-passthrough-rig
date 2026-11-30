"""diff-config-space.py on synthetic dumps: the diff it names, and the refusals (plan/0010)."""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
DIFF = RIG / "diff-config-space.py"


def dump(tmp_path, guest_words, host_words, with_host=True):
    """Two 256-byte dumps as 32-byte hex lines; words are a {offset: 4 bytes} override."""
    base = bytearray(256)

    def build(words):
        data = bytearray(base)
        for off, value in words.items():
            data[off:off + 4] = value
        return data

    def lines(prefix, data):
        out = []
        for i in range(0, 256, 32):
            out.append("%s %s" % (prefix, bytes(data[i:i + 32]).hex()))
        return out

    ev = tmp_path / "evidence.txt"
    body = lines("guestcfg", build(guest_words))
    if with_host:
        body += lines("hostcfg", build(host_words))
    ev.write_text("\n".join(body) + "\n")
    return ev


def run(ev):
    return subprocess.run([sys.executable, str(DIFF), str(ev)], capture_output=True, text=True)


def test_equal_dumps_report_no_difference(tmp_path):
    r = run(dump(tmp_path, {}, {}))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "outcome: 0 differing dword(s)" in r.stdout


def test_a_command_register_difference_is_named(tmp_path):
    r = run(dump(tmp_path, {0x04: b"\x07\x00\x10\x00"}, {}))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0x04 command/status" in r.stdout
    assert "guest 07001000 host 00000000" in r.stdout


def test_a_missing_host_view_is_refused(tmp_path):
    r = run(dump(tmp_path, {}, {}, with_host=False))
    assert r.returncode == 1
    assert "FAIL the host dump" in r.stdout
