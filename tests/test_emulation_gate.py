"""The emulation gate (plan/0012#the-emulation-gate-before-every-boot).

Every boot runs the candidate's touched functions through the harness first. The gate's
job is narrow and mechanical: refuse a candidate whose emulation fails, so a corrupted
patch never spends a card session. It is not Q1's judge - the ucode identity is
`smc-load-verdict.py`'s - so its checks hold for the unpatched base and for any candidate
alike:

  - the family guard executes to its reject on a tag below the low bound;
  - the same guard's accept path reaches the pre-check call with the image table;
  - each firmware image reaches only the chip it was built for (call/0064);
  - `CIslands_UploadSMCFirmware` copies exactly the source region its descriptor names.

The seeded fault is an invalid opcode at the guard's entry, which is what a slipped patch
looks like to the CPU.
"""
import os
import shutil
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GATE = os.path.join(RIG, "emulation-gate.py")
BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-routing.sys")
GUARD_ENTRY_FILE = 0xFEEB4        # push rbx


def run(*args):
    return subprocess.run([sys.executable, GATE, *args], capture_output=True, text=True)


def test_the_gate_passes_the_unpatched_base():
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    r = run(BASE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS" in r.stdout
    assert "guard-reject" in r.stdout and "smc-copy" in r.stdout


def test_the_gate_passes_the_smc_routing_candidate():
    if not os.path.exists(CANDIDATE):
        pytest.skip("the candidate is not built on this machine")
    r = run(CANDIDATE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "chip-routing" in r.stdout


def failed_checks(stdout):
    return [line.split()[1] for line in stdout.splitlines() if line.startswith("FAILED")]


def test_the_gate_refuses_a_seeded_faulty_candidate(tmp_path):
    """One invalid opcode at the guard's entry is enough: the gate must refuse."""
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    faulty = tmp_path / "faulty.sys"
    shutil.copyfile(BASE, faulty)
    data = bytearray(faulty.read_bytes())
    data[GUARD_ENTRY_FILE] = 0xFF       # was 0x53 (push rbx)
    faulty.write_bytes(bytes(data))
    r = run(str(faulty))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "guard-reject" in r.stdout


def test_input_error(tmp_path):
    r = run(str(tmp_path / "absent.sys"))
    assert r.returncode == 2


def test_a_channel_build_is_gated_before_the_image_is_copied():
    """The gate is enforced where a candidate becomes a channel: a refused candidate must
    never reach the image. This pins the order in the build script (the script needs sudo to
    mount, so the test reads it rather than running it)."""
    script = open(os.path.join(RIG, "channel-image.sh")).read()
    gate = script.index('emulation-gate.py" "$CANDIDATE"')
    copy = script.index('cp "$BASE_CHANNEL" "$OUT"')
    assert gate < copy, "the gate must run before the base channel is copied"


# --- structural header check (plan/0012/REMEDIATION.md phase B) ---------------------------------
# Two ladder boots faulted at the first byte of an added section because `Characteristics` was
# written at the wrong offset: the section header's fields are read by the loader, and the emulation
# harness maps every section the same way, so the gate checks the header the loader reads.
CNT_CODE = 0x00000020
MEM_EXECUTE = 0x20000000


def pe_header(data):
    import struct
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    sizeopt = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    return pe, nsec, sizeopt, opt


def section_offset(data, name):
    import struct
    pe, nsec, sizeopt, opt = pe_header(data)
    for i in range(nsec):
        h = opt + sizeopt + 40 * i
        if data[h:h + 8].rstrip(b"\0").decode() == name:
            return h
    raise AssertionError("no section %s" % name)


def test_the_gate_refuses_a_code_section_without_mem_execute(tmp_path):
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    import struct
    data = bytearray(open(BASE, "rb").read())
    h = section_offset(data, ".text")
    chars = struct.unpack_from("<I", data, h + 36)[0]
    struct.pack_into("<I", data, h + 36, chars & ~MEM_EXECUTE)
    p = tmp_path / "no-exec.sys"
    p.write_bytes(bytes(data))
    r = run(str(p))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "pe-headers" in r.stdout


def test_the_gate_refuses_a_section_with_zero_characteristics(tmp_path):
    """The actual regression: Characteristics written at offset 32 landed at 0x0."""
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    import struct
    data = bytearray(open(BASE, "rb").read())
    h = section_offset(data, ".reloc")
    struct.pack_into("<I", data, h + 36, 0)
    p = tmp_path / "zero-chars.sys"
    p.write_bytes(bytes(data))
    r = run(str(p))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "pe-headers" in r.stdout


def test_the_gate_refuses_a_sizeofimage_that_does_not_cover_the_sections(tmp_path):
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    import struct
    data = bytearray(open(BASE, "rb").read())
    pe, nsec, sizeopt, opt = pe_header(data)
    struct.pack_into("<I", data, opt + 56, 0x1000)
    p = tmp_path / "short-image.sys"
    p.write_bytes(bytes(data))
    r = run(str(p))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "pe-headers" in r.stdout


def test_the_gate_refuses_a_section_table_outside_the_headers(tmp_path):
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    import struct
    data = bytearray(open(BASE, "rb").read())
    pe, nsec, sizeopt, opt = pe_header(data)
    struct.pack_into("<I", data, opt + 60, 0x100)
    p = tmp_path / "short-headers.sys"
    p.write_bytes(bytes(data))
    r = run(str(p))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "pe-headers" in r.stdout


@pytest.mark.parametrize("path", [
    "candidates/smc-load", "candidates/ladder-r1", "candidates/ladder-r2",
    "candidates/ladder-r3", "candidates/superset", "rea/combined-ati2mtag"])
def test_the_gate_refuses_the_superseded_0x79_routing(path):
    """call/0064: these carry the 0x79 bound. Chip routing is the only check each fails; the
    ladder is rebuilt on the smc-routing delta before it boots again."""
    path = os.path.join(RIG, "work", "%s.sys" % path)
    if not os.path.exists(path):
        pytest.skip("the candidate is not on this machine")
    r = run(path)
    assert r.returncode == 1, r.stdout + r.stderr
    assert failed_checks(r.stdout) == ["chip-routing"], r.stdout


def test_arm_staging_gates_each_candidate_before_the_image_is_copied():
    """Decision 1: the staging path runs the gate, not only graft-check. The five arm images were
    first staged by a bypass loop; this pins the gated script's order the way channel-image's is."""
    script = open(os.path.join(RIG, "stage-arm-channels.sh")).read()
    gate = script.index('emulation-gate.py" "$CAND"')
    copy = script.index('cp "$BASE_CHANNEL" "$IMG"')
    assert gate < copy, "the emulation gate must run before the arm image is copied"
    for arm in ("bare", "r1", "r2", "r3", "superset"):
        assert "[%s]=" % arm in script, "arm %s is not staged by the script" % arm
    assert 'guest-running.sh" check' in script


def test_the_gate_refuses_a_powertune_stub_that_leaves_rbx_unset(tmp_path):
    """Measured 2026-12-15: the stub jumped to the after-select label without `mov rbx,rcx`, and
    the card froze on the access violation. NOP the three bytes and the gate must refuse."""
    path = os.path.join(RIG, "work", "candidates", "superset.sys")
    if not os.path.exists(path):
        pytest.skip("the candidate is not built on this machine")
    import struct
    data = bytearray(open(path, "rb").read())
    pe, nsec, sizeopt, opt = pe_header(data)
    for i in range(nsec):
        h = opt + sizeopt + 40 * i
        if data[h:h + 8].rstrip(b"\0").decode() == ".ptstub":
            raw = struct.unpack_from("<I", data, h + 20)[0]
            break
    else:
        raise AssertionError("no .ptstub")
    assert data[raw:raw + 3] == b"\x48\x8b\xd9", data[raw:raw + 3].hex()
    data[raw:raw + 3] = b"\x90\x90\x90"
    p = tmp_path / "no-rbx.sys"
    p.write_bytes(bytes(data))
    r = run(str(p))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout
    assert "powertune-select" in r.stdout
