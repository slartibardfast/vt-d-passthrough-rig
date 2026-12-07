r"""The desktop witness: built for the loader that has to accept it, writing bytes a decoder accepts.

XP x64 refused an earlier screenshot tool before `main` ran, because the default mingw-w64 link pulls
the UCRT thunks and that runtime is not in the OS. From inside the guest the loss is invisible: no
file appears, which is also what an empty desktop looks like. So the build rule is pinned three ways:
the source may not include a CRT header, the build refuses a binary that imports one, and the refusal
is demonstrated against a binary that really does import one rather than against a grep.

The picture itself is checked the same way, by an independent reader rather than by this project's own
arithmetic: `tests/bmp_harness.c` compiles the writer the witness includes and PIL says what came out.
And the claim that reads both artifacts in a run directory is pinned here too, because a grader that
cannot tell "no picture" from "a picture that does not decode" turns an instrument failure into a
finding about the device.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
CC = os.environ.get("CC", "x86_64-w64-mingw32-gcc")
OBJDUMP = os.environ.get("OBJDUMP", "x86_64-w64-mingw32-objdump")
SRC = RIG / "install-channel" / "desktop-witness.c"
BUILDER = RIG / "build-desktop-witness.sh"

# Only the two tests that link a Windows binary need the cross toolchain. The reader of the bitmap
# and the grader's claim rules need a host, not a cross-compiler, so they run wherever the suite runs.
requires_toolchain = pytest.mark.skipif(
    not (shutil.which(CC) and shutil.which(OBJDUMP)),
    reason="the Windows toolchain is not on this machine: install gcc-mingw-w64-x86-64 and binutils")


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, (RIG / file).as_posix())
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lv = load("load_verify", "load-verify.py")


def imports_of(exe):
    out = subprocess.run([OBJDUMP, "-p", str(exe)], capture_output=True, text=True, check=True).stdout
    return [m.group(1) for m in re.finditer(r"DLL Name:\s*(\S+)", out)]


def _python_with_pil():
    """The first interpreter on this machine that can decode a bitmap, or None if there is none."""
    for candidate in (sys.executable, "/usr/bin/python3"):
        if subprocess.run([candidate, "-c", "import PIL"], capture_output=True).returncode == 0:
            return candidate
    return None


# Run as `python -c DECODE path.bmp`: prints what a decoder independent of the writer sees, as JSON.
DECODE = (
    "import json,sys\n"
    "from PIL import Image\n"
    "im = Image.open(sys.argv[1]); im.load()\n"
    "w,h = im.size\n"
    "print(json.dumps({'format': im.format, 'mode': im.mode, 'size': [w, h],\n"
    "  'pixels': [[im.getpixel((x, y)) for x in range(w)] for y in range(h)]}))\n"
)


def test_the_source_calls_only_the_apis_of_the_era():
    """No stdio, no stdlib, no string.h: the witness formats its own numbers and writes handles."""
    src = SRC.read_text()
    for banned in ("<stdio.h>", "<stdlib.h>", "<string.h>", "<tchar.h>", "printf(", "malloc(", "fopen("):
        assert banned not in src, "%s would pull the CRT the loader refuses" % banned
    assert "-nostdlib" in BUILDER.read_text() and "EntryPoint" in src


@requires_toolchain
def test_the_build_produces_a_binary_the_loader_accepts(tmp_path):
    out = tmp_path / "desktop-witness.exe"
    got = subprocess.run([str(BUILDER), "--out", str(out)], capture_output=True, text=True, cwd=str(RIG))
    assert got.returncode == 0, got.stdout + got.stderr
    names = [i.lower() for i in imports_of(out)]
    assert not [n for n in names if "crt" in n or "ucrt" in n or n == "msvcrt.dll"], names
    assert {"gdi32.dll", "kernel32.dll", "user32.dll"} >= set(names), \
        "the witness may only ask for the three DLLs XP already has: %s" % names
    header = subprocess.run([OBJDUMP, "-p", str(out)], capture_output=True, text=True,
                            check=True).stdout
    subsys = re.search(r"MajorSubsystemVersion\s+(\d+)\s*\n?\s*MinorSubsystemVersion\s+(\d+)", header)
    assert subsys and (int(subsys.group(1)), int(subsys.group(2))) >= (5, 2), \
        "a subsystem version above the OS's reads as a binary for another system"


@requires_toolchain
def test_the_guard_refuses_the_shape_that_actually_failed(tmp_path):
    """A default-link build is the historical failure, so the guard is tried against one."""
    if not shutil.which(OBJDUMP):
        pytest.skip("objdump is not available to read the import table")
    bad_c = tmp_path / "bad.c"
    bad_c.write_text('#include <stdio.h>\nint main(void){printf("hi\\n");return 0;}\n')
    bad = tmp_path / "bad.exe"
    subprocess.run([CC, "-o", str(bad), str(bad_c)], check=True, capture_output=True)
    assert any("crt" in n.lower() or "ucrt" in n.lower() for n in imports_of(bad)), \
        "the default link no longer imports a CRT, so this test has stopped testing the failure"
    got = subprocess.run([str(BUILDER), "--check", str(bad)], capture_output=True, text=True, cwd=str(RIG))
    assert got.returncode == 1, got.stdout + got.stderr
    assert "REFUSED" in got.stderr and "XP x64" in got.stderr


@pytest.mark.skipif(not shutil.which("gcc"),
                    reason="no native compiler, so the witness's writer was never run")
def test_the_writer_the_witness_uses_makes_the_picture_a_decoder_sees(tmp_path):
    """The bitmap's byte layout, checked on this host by a decoder that shares no code with the writer.

    The witness cannot run here: it needs a desktop. So `tests/bmp_harness.c` compiles the very
    header the witness includes, against a known pattern, and PIL says what the file actually is.
    A width written two bytes late gives a file of the right length that reads as a picture, which is
    why the check has to be a decoder and not a length.
    """
    harness, exe = RIG / "tests" / "bmp_harness.c", tmp_path / "bmp_harness"
    built = subprocess.run(["gcc", "-Wall", "-Wextra", "-Werror", "-I", str(RIG / "install-channel"),
                            str(harness), "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    ran = subprocess.run([str(exe), str(tmp_path)], capture_output=True, text=True, check=True)
    assert "odd written" in ran.stdout and "even written" in ran.stdout, ran.stdout
    assert "bad-stride refused" in ran.stdout, \
        "a grab padded another way must be refused: written anyway it decodes as a plausible picture"

    python = _python_with_pil()
    if python is None:
        pytest.skip("no python on this machine has Pillow, so the bitmap was written but never decoded: "
                    "install it with `./venv/bin/pip install pillow`")
    for name, w, h in (("odd", 5, 3), ("even", 4, 2)):
        out = subprocess.run([python, "-c", DECODE, str(tmp_path / (name + ".bmp"))],
                             capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        got = json.loads(out.stdout)
        assert got["format"] == "BMP" and got["mode"] == "RGB", got
        assert got["size"] == [w, h], \
            "%s.bmp decodes as %s, not %dx%d: the header does not say what the file contains" \
            % (name, got["size"], w, h)
        want = [[[128, y * 20, x * 10] for x in range(w)] for y in range(h)]
        assert got["pixels"] == want, "%s.bmp has the right size and the wrong pixels: %s" % (name, got["pixels"])


def test_the_offset_asserts_and_the_shared_header_are_both_still_there():
    """The layout is checked by the compiler, so the guard is only as good as its own presence."""
    header = (RIG / "install-channel" / "bmp-write.h").read_text()
    for field in ("file_size", "data_offset", "width", "height", "planes", "bits", "image_bytes"):
        assert "__builtin_offsetof" in header and field in header, \
            "no offset assert for %s: the layout is hand-counted again" % field
    assert "#pragma pack" in header, "unpacked structs give a header with padding in it"
    assert '#include "bmp-write.h"' in SRC.read_text(), \
        "the witness has its own copy of the writer, and the checked one is not the shipped one"
    assert "bmp-write.h" in (RIG / "tests" / "bmp_harness.c").read_text(), \
        "the harness writes a copy, so the decoder is checking the copy"


def test_the_session_runs_it_on_the_volume_it_finds_and_the_run_collects_both_artifacts():
    """The witness answers only from inside a logged-on session, so its absence must be a refused capture.

    Every clause is a way this could go wrong and be invisible: a named letter the guest did not
    assign, a stale bitmap from an earlier boot read as this run's, no line at all when the volume
    is missing, and a tool that ran while nothing collected its two files.
    """
    sys.path.insert(0, str(RIG))
    import channel_lint
    for hook in sorted((RIG / "install-channel").glob("startup-hook*.bat")):
        src = hook.read_bytes().decode("utf-8")
        assert "call %FOUND%:\\probe\\desktop-witness.exe" in src, \
            "%s reaches for the tool without using the volume the hook already discovered" % hook.name
        assert "witness rc=%ERRORLEVEL%" in src, "%s runs it without recording the answer" % hook.name
        assert "witness-skipped no driver volume" in src, \
            "%s goes silent when the volume is not there" % hook.name
        assert "del /f /q %SystemRoot%\\desktop.bmp" in src, \
            "%s would let a bitmap from another boot grade as this run's" % hook.name
        assert channel_lint.offending_letters(src) == [], "%s names a boot-chosen letter" % hook.name
    loop = (RIG / "run-experiment.sh").read_text()
    assert '"WINDOWS/desktop.bmp"' in loop and '"WINDOWS/display-devices.txt"' in loop, \
        "the read-back would leave the witness on the volume"
    staged = (RIG / "stage-install-channel.sh").read_text()
    assert "desktop-witness.exe:probe/desktop-witness.exe" in staged, "nothing puts it on the volume"


WITNESS = (
    "desktop 1280x1024 bits=32 planes=1\n"
    "device[0] name=\\\\.\\DISPLAY1 devicestring=Radeon HD 4550 flags=0x15 attached-to-desktop primary\n"
    "  monitor name=\\\\.\\DISPLAY1\\Monitor0 devicestring=Generic PnP Monitor flags=0x1\n"
)


def witness_run(tmp_path, devices=None, bmp=None, capture=None):
    """A run directory holding exactly the witness artifacts a boot would leave."""
    run = tmp_path / "run"
    (run / "evidence" / "WINDOWS").mkdir(parents=True)
    ev = run / "evidence" / "WINDOWS"
    if devices is not None:
        (ev / "display-devices.txt").write_text(devices)
    if bmp is not None:
        (ev / "desktop.bmp").write_bytes(bmp)
    if capture is not None:
        (ev / "capture.txt").write_text(capture)
    return run


class StubImage:
    """A stand-in decoder, so the grader's rule is tested where the suite runs.

    The venv has no Pillow, and the bytes are checked against the real decoder by the harness test
    above. What this tests is the comparison the grader makes between two statements of one size.
    """

    def __init__(self, size, mode="RGB"):
        self.size, self.mode = size, mode

    def load(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def stub_decoder(monkeypatch, size=None, raises=None):
    image = types.ModuleType("PIL.Image")
    pil = types.ModuleType("PIL")
    pil.Image = image

    def open_(path):
        if raises:
            raise raises
        return StubImage(size)

    image.open = open_
    monkeypatch.setitem(sys.modules, "PIL", pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", image)


def test_an_absent_witness_blames_the_instrument_and_says_which_branch(tmp_path):
    """Three different ways to have no picture, and the reader must know which one it is looking at."""
    run = witness_run(tmp_path, capture="capture-start n1\nwitness-skipped no driver volume nonce=n1\n")
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "UNWITNESSED" and "found no driver volume" in got.detail, got.detail
    assert "./build-desktop-witness.sh" in got.remedy and "./stage-install-channel.sh" in got.remedy, \
        got.remedy

    run = witness_run(tmp_path / "hook-never-reached-it", capture="capture-start n1\n")
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "UNWITNESSED" and "no witness line" in got.detail, got.detail


def test_a_session_that_refused_the_copy_is_the_guest_answering(tmp_path):
    """`BitBlt` failing is a fact about the desktop, so it must not be written as a rig gap."""
    run = witness_run(tmp_path, devices=WITNESS + "bitblt failed gle=0x5\n")
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "FAIL", got.state
    assert "bitblt failed" in got.detail and "refused the copy" in got.detail, got.detail
    assert "videoctl.txt" in got.remedy, "the next thing to read is the mode, not the staging"


def test_a_bitmap_that_disagrees_with_the_session_about_its_size_is_not_evidence(tmp_path, monkeypatch):
    run = witness_run(tmp_path, devices=WITNESS + "bitblt and bmp ok\n", bmp=b"pixels")
    stub_decoder(monkeypatch, size=(1024, 1280))
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "FAIL", got.state
    assert "1024x1280" in got.detail and "1280x1024" in got.detail, got.detail


def test_a_bitmap_no_decoder_accepts_blames_the_writer(tmp_path, monkeypatch):
    run = witness_run(tmp_path, devices=WITNESS + "bitblt and bmp ok\n", bmp=b"garbage")
    stub_decoder(monkeypatch, raises=OSError("cannot identify image file"))
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "FAIL" and "does not decode" in got.detail, got.detail
    assert "./build-desktop-witness.sh" in got.remedy, got.remedy


def test_the_desktop_passes_only_when_both_statements_of_the_picture_agree(tmp_path, monkeypatch):
    run = witness_run(tmp_path, devices=WITNESS + "bitblt and bmp ok\n", bmp=b"pixels")
    stub_decoder(monkeypatch, size=(1280, 1024))
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "PASS", got.detail
    assert "1 attached to the desktop" in got.detail and "Radeon HD 4550" in got.detail, got.detail


def test_the_grader_never_attests_a_picture_it_could_not_read(tmp_path, monkeypatch):
    """The suite runs in a venv without Pillow, and that has to read as unmeasured rather than as success."""
    run = witness_run(tmp_path, devices=WITNESS + "bitblt and bmp ok\n", bmp=b"pixels")
    monkeypatch.setitem(sys.modules, "PIL", None)
    got = lv.Claim("desktop", False)
    lv.grade_desktop(run, got)
    assert got.state == "UNWITNESSED" and "could not decode" in got.detail, got.detail


def test_the_report_carries_the_desktop_line_for_every_run():
    """A claim that is never assembled is never read, and the split boot is the run that needs it."""
    src = (RIG / "load-verify.py").read_text()
    assert 'Claim("desktop", False)' in src, "the claim is not in the report"
    assert 'grade_desktop(run, by["desktop"])' in src, "the claim is assembled and never graded"
