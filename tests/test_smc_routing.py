"""The SMC load delta in its XP form (plan/0012#the-hawaii-smc-load-delta, call/0064).

hwmgr+8 is the ASIC revision, not the family. PECI_SetupInitInfo fills {family, ASIC id,
revision} and PHM_Initialize copies them to hwmgr+0, +4 and +8; the card's hang dump holds
{0x78, 0x67B0, 0x28}. The driver's own tables test it as [0x14,0x28) Bonaire and [0x28,0x3C)
Hawaii. The candidate carries Hawaii's SMC image, so its upload guard admits Hawaii alone, and
the MC upload never writes the built-in Bonaire microcode to another chip.

Skipped, never faked, when an image is not on this machine.
"""
import hashlib
import json
import mmap
import os
import struct
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import emulate
import graft
import slot_container

BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
GRAFT = os.path.join(RIG, "fixtures", "graft")
MANIFEST = os.path.join(GRAFT, "manifest-smc-routing.json")
EXPECT = os.path.join(GRAFT, "manifest-smc-routing.expect.json")
UCODE = os.path.join(GRAFT, "hawaii_smc.bin")
DUMP = os.path.join(RIG, "work", "runs", "kd-cycle-03-20261213T184320Z", "hang-dump.elf")

SMC_GUARD, SMC_CALL, SMC_FAIL = 0x10B105, 0x10B122, 0x10B12E
MC_ENTRY, MC_UPLOAD_CALL = 0x10F8B4, 0x10F91D
READ_ACCESSOR = 0xE8358
IMAGE_TABLE = 0x34BF10
SRC = (0x319F20, 0x319F20 + 0x1FDEC)

HAWAII = (0x28, 0x3B)
OTHERS = (0x00, 0x13, 0x14, 0x27, 0x3C, 0x50, 0x78)


def need(path):
    if not os.path.exists(path):
        pytest.skip("%s is not on this machine; nothing is faked" % os.path.relpath(path, RIG))
    return open(path, "rb").read()


@pytest.fixture(scope="module")
def base():
    return need(BASE)


@pytest.fixture(scope="module")
def candidate(base):
    return graft.apply_manifest(base, json.load(open(MANIFEST)), {"hawaii_smc.bin": need(UCODE)})


def hwmgr(h, revision):
    a = emulate.SCRATCH_BASE
    h.write_bytes(a, bytes(0x420))
    h.write_bytes(a, struct.pack("<III", 0x78, 0x67B0, revision))
    h.write_bytes(a + 0x3FC, struct.pack("<I", 0x40000))
    return a


def smc_guard(image, revision):
    import unicorn.x86_const as xc
    h = emulate.Harness(image)
    h.bind_imports()
    a = hwmgr(h, revision)
    h.uc.reg_write(xc.UC_X86_REG_RBX, a)
    h.uc.reg_write(xc.UC_X86_REG_RDI, a)
    r = h.call_function(SMC_GUARD, stop_at=(SMC_CALL, SMC_FAIL))
    assert r["reason"] == "stopped_at", r
    if h.uc.reg_read(xc.UC_X86_REG_RIP) == SMC_CALL:
        assert r["regs"]["RDX"] == IMAGE_TABLE
        return True
    return False


def mc_task(image, revision, running):
    """'upload' when the Bonaire microcode would be written, else the task's return value."""
    h = emulate.Harness(image)
    h.bind_imports()
    h.stub_function(READ_ACCESSOR, lambda regs: running)
    r = h.call_function(MC_ENTRY, rcx=hwmgr(h, revision), stop_at=(MC_UPLOAD_CALL,))
    return "upload" if r["reason"] == "stopped_at" else r["regs"]["RAX"]


def test_the_driver_fills_hwmgr_8_with_the_revision(base):
    """PECI selector 4 ("Could not get ASIC Revision.") -> InitInfo+8 -> hwmgr+8."""
    def at(va, n):
        return base[va - 0x10A00:va - 0x10A00 + n]
    assert at(0xD9F00, 9) == bytes.fromhex("4c8d4708" "ba04000000")   # lea r8,[rdi+8]; mov edx,4
    assert at(0xCFF63, 3) == bytes.fromhex("8b4608")                  # mov eax,[rsi+8]
    assert at(0xCFF76, 3) == bytes.fromhex("894708")                  # mov [rdi+8],eax


def test_the_card_reports_revision_0x28():
    if not os.path.exists(DUMP):
        pytest.skip("the kd-cycle-03 hang dump is not on this machine")
    with open(DUMP, "rb") as f:
        m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        assert m.find(struct.pack("<III", 0x78, 0x67B0, 0x28)) >= 0
        assert m.find(struct.pack("<III", 0x78, 0x67B0, 0x78)) < 0


def test_the_stock_guard_pairs_bonaire_with_the_stock_bonaire_image(base):
    assert slot_container.chip_of(base[SRC[0]:SRC[1]]) == "bonaire"
    assert smc_guard(base, 0x14) and smc_guard(base, 0x27)
    assert not smc_guard(base, 0x28)


@pytest.mark.parametrize("revision", HAWAII)
def test_the_candidate_admits_hawaii(candidate, revision):
    assert smc_guard(candidate, revision)


@pytest.mark.parametrize("revision", OTHERS)
def test_the_candidate_rejects_every_other_chip(candidate, revision):
    assert not smc_guard(candidate, revision)
    assert mc_task(candidate, revision, 1) == 2


def test_the_candidate_image_is_hawaiis(candidate):
    assert slot_container.chip_of(candidate[SRC[0]:SRC[1]]) == "hawaii"
    assert candidate[SRC[0]:SRC[1]] == need(UCODE)[0x100:]


@pytest.mark.parametrize("revision", HAWAII)
def test_the_mc_task_passes_a_running_controller_and_never_uploads(candidate, revision):
    assert mc_task(candidate, revision, 1) == 1
    assert mc_task(candidate, revision, 0) == 2


def test_the_superseded_bound_would_have_uploaded_bonaires_microcode(base):
    """Why the MC half is part of this delta: the 0x79 form reaches the upload on Hawaii."""
    old = bytearray(base)
    old[0xFEEC6] = 0x79
    assert mc_task(bytes(old), 0x28, 0) == "upload"


def test_the_change_is_only_the_named_surface(base, candidate):
    allowed = [(0x150, 0x154), (0xFA708, 0xFA709), (0xFA70E, 0xFA70F), (0xFEEBD, 0xFEEBE),
               (0xFEEC6, 0xFEEC7), (0xFEEDA, 0xFEEDC), SRC]
    assert len(base) == len(candidate)
    bad = [hex(i) for i, (a, b) in enumerate(zip(base, candidate))
           if a != b and not any(lo <= i < hi for lo, hi in allowed)]
    assert not bad, bad[:8]


def test_graft_check_accepts_it_as_deployable():
    need(BASE)
    r = subprocess.run([sys.executable, os.path.join(RIG, "graft-check.py"), "--base", BASE,
                        "--manifest", MANIFEST, "--expect", EXPECT, "--dry-run",
                        "--require-deployable"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_built_candidate_is_the_expected_output(candidate):
    path = os.path.join(RIG, "work", "candidates", "smc-routing.sys")
    assert need(path) == candidate
    assert hashlib.sha256(candidate).hexdigest() == json.load(open(EXPECT))["output_sha256"]


def smc_guard_blocks(image, revision, out=None):
    import unicorn.x86_const as xc
    h = emulate.Harness(image, coverage=True)
    h.bind_imports()
    a = hwmgr(h, revision)
    h.uc.reg_write(xc.UC_X86_REG_RBX, a)
    h.uc.reg_write(xc.UC_X86_REG_RDI, a)
    h.call_function(SMC_GUARD, stop_at=(SMC_CALL, SMC_FAIL))
    if out:
        h.write_coverage(out)
    return set(h.coverage_data()["blocks"])


def test_the_delta_adds_blocks_on_the_accept_path_only(base, candidate, tmp_path):
    """On this card's revision the footprint is the accept block in place of the assert block."""
    maps = os.path.join(RIG, "work", "maps")
    os.makedirs(maps, exist_ok=True)
    before = smc_guard_blocks(base, 0x28, os.path.join(maps, "coverage-8a77818c-smcguard.tsv"))
    after = smc_guard_blocks(candidate, 0x28,
                             os.path.join(maps, "coverage-80692cd9-smcguard.tsv"))
    accept = 0x10B111
    assert after - before == {accept}
    assert before - after <= {SMC_FAIL}
