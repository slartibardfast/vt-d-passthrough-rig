"""The instruction-RAM compare tool (plan/0011)."""
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent


def run(*args):
    return subprocess.run([sys.executable, str(RIG / "compare-hawaii-me.py"), *map(str, args)],
                          capture_output=True, text=True)


def firmware(path, words, version=0xBB):
    """A plain .bin with the layout the driver parses: size at +20, array at +24."""
    raw = bytearray(0x20 + 4 * len(words))
    raw[0:4] = len(raw).to_bytes(4, "little")
    raw[4:8] = (0x20).to_bytes(4, "little")
    raw[16:20] = version.to_bytes(4, "little")
    raw[20:24] = (4 * len(words)).to_bytes(4, "little")
    raw[24:28] = (0x20).to_bytes(4, "little")
    for i, w in enumerate(words):
        raw[0x20 + 4 * i:0x24 + 4 * i] = w.to_bytes(4, "little")
    path.write_bytes(raw)


def report(path, sections):
    lines = []
    for name, words in sections:
        lines += ["=== %s ===" % name] + \
                 ["%s %d 0x%08x" % (name, i, w) for i, w in enumerate(words)]
    path.write_text("\n".join(lines) + "\n")


def test_matching_dump_exits_clean(tmp_path):
    words = [0x11111111, 0x22222222, 0x33333333]
    r, f = tmp_path / "report.txt", tmp_path / "me.bin"
    report(r, [("meram", words)])
    firmware(f, words)
    out = run(r, "--me", f, "--pfp", tmp_path / "absent.bin")
    assert out.returncode == 0, out.stdout
    assert "MATCH meram" in out.stdout
    assert "file version 0xbb, 3 ucode dwords; the report holds 3, compared 3" in out.stdout


def test_first_divergence_is_named(tmp_path):
    words = [0x1000 + i for i in range(8)]
    dump = list(words)
    dump[5] = 0xDEADBEEF
    r, f = tmp_path / "report.txt", tmp_path / "me.bin"
    report(r, [("meram", dump)])
    firmware(f, words)
    out = run(r, "--me", f, "--pfp", tmp_path / "absent.bin")
    assert out.returncode == 1, out.stdout
    assert "differs at 5: file 0x00001005, card 0xdeadbeef" in out.stdout


def test_partial_coverage_is_reported_not_failed(tmp_path):
    words = [0x2000 + i for i in range(10)]
    r, f = tmp_path / "report.txt", tmp_path / "me.bin"
    report(r, [("meram", words[:4])])
    firmware(f, words)
    out = run(r, "--me", f, "--pfp", tmp_path / "absent.bin")
    assert out.returncode == 0, out.stdout
    assert "the first 4 of the file's 10 ucode dwords" in out.stdout


def test_hyphenated_section_names_parse(tmp_path):
    words = [0x3000 + i for i in range(4)]
    r, f = tmp_path / "report.txt", tmp_path / "me.bin"
    report(r, [("meram-ro", words)])
    firmware(f, words)
    out = run(r, "--me", f, "--pfp", tmp_path / "absent.bin", "--ce", tmp_path / "absent.bin")
    assert out.returncode == 0, out.stdout
    assert "MATCH meram-ro" in out.stdout


def test_absent_dump_is_unusable(tmp_path):
    r = tmp_path / "report.txt"
    r.write_text("=== uname ===\nLinux\n")
    out = run(r, "--me", tmp_path / "x.bin", "--pfp", tmp_path / "y.bin")
    assert out.returncode == 2, out.stdout
    assert "no meram or pfp dump" in out.stdout
