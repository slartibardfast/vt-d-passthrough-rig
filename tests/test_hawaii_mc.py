"""Hawaii's own memory-controller microcode (call/0067, plan/0012#the-hawaii-smc-load-delta).

The VBIOS leaves this card's memory sequencer stopped, so TF_PhwCIslands_UploadMCFirmware must load
it or the whole PowerPlay start aborts before the SMC load. The driver ships Bonaire's data only.
The delta hands the driver's own writer Hawaii's register pairs and microcode, from the Win7 14.4
atikmdag, whose record for Hawaii has the same layout.

The oracle for the register sequence is Linux's cik.c/ci_mc_load_microcode, which runs on this card.
Skipped, never faked, when an image is not on this machine.
"""
import importlib.util
import json
import os
import struct
import subprocess
import sys

import pytest
import unicorn.x86_const as xc

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import emulate
import graft

GRAFT = os.path.join(RIG, "fixtures", "graft")
MANIFEST = os.path.join(GRAFT, "manifest-hawaii-mc.json")
DONOR = "donor-mc-hawaii-win7-14.4.bin"
BASE = os.path.join(RIG, "work", "candidates", "smc-routing.sys")
WIN7 = os.path.join(RIG, "work", "rea", "win7-x64-atikmdag.sys")
LINUX = "/usr/lib/firmware/radeon/hawaii_mc.bin.zst"

MC_ENTRY, UPLOAD_CALL = 0x10F8B4, 0x10F91D
READ, WRITE, WAIT = 0xE8358, 0xE83B0, 0xE8444
SUP_CNTL, SUP_PGM, IO_INDEX, IO_DATA, TRAIN = 0xA32, 0xA33, 0xA91, 0xA92, 0xA3A
PAIRS, WORDS = 22, 8091
S = emulate.SCRATCH_BASE


def need(path):
    if not os.path.exists(path):
        pytest.skip("%s is not on this machine; nothing is faked" % path)
    return open(path, "rb").read()


@pytest.fixture(scope="module")
def donor():
    return need(os.path.join(GRAFT, DONOR))


@pytest.fixture(scope="module")
def candidate(donor):
    return graft.apply_manifest(need(BASE), json.load(open(MANIFEST)), {DONOR: donor})


def gate():
    spec = importlib.util.spec_from_file_location("gate", os.path.join(RIG, "emulation-gate.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_task(image, revision, running=0):
    """The task start to finish: its return value and every register write and wait, in order."""
    h = emulate.Harness(image)
    h.bind_imports()
    log = []

    def arg(uc, reg):
        return uc.reg_read(reg) & 0xFFFFFFFF

    RDX, R8 = xc.UC_X86_REG_RDX, xc.UC_X86_REG_R8
    h.write_bytes(S, bytes(0x4000))
    h.write_bytes(S, struct.pack("<III", 0x78, 0x67B0, revision))
    h.write_bytes(S + 0x48, struct.pack("<Q", S + 0x1000))
    h.stub_function(READ, lambda uc: running if arg(uc, RDX) == SUP_CNTL else 0)
    h.stub_function(WRITE, lambda uc: log.append((arg(uc, RDX), arg(uc, R8))) or 1)
    h.stub_function(WAIT, lambda uc: log.append(("wait", arg(uc, RDX), arg(uc, R8))) or 1)
    r = h.call_function(MC_ENTRY, rcx=S)
    assert r["reason"] == "returned", r
    return r["regs"]["RAX"], log


def linux_sequence(donor):
    w = struct.unpack("<%dI" % (len(donor) // 4), donor)
    seq = [(SUP_CNTL, 8), (SUP_CNTL, 0x10)]
    for i in range(PAIRS):
        seq += [(IO_INDEX, w[2 * i]), (IO_DATA, w[2 * i + 1])]
    seq += [(SUP_PGM, v) for v in w[2 * PAIRS:]]
    return seq + [(SUP_CNTL, 8), (SUP_CNTL, 4), (SUP_CNTL, 1),
                  ("wait", TRAIN, 0x40000000), ("wait", TRAIN, 0x80000000)]


def test_the_donor_is_the_win7_drivers_record_for_hawaii(donor):
    assert len(donor) == PAIRS * 8 + WORDS * 4
    w7 = need(WIN7)
    assert w7[0x3300A0:0x3300A0 + len(donor)] == donor
    # {config, 0, 0; pairs, 22; microcode, 8091}: the layout this driver's record has at 0x353BB0
    assert struct.unpack_from("<QQQQQQQ", w7, 0x330060) == (
        0, 0, 0, 0x3418A0, PAIRS, 0x341950, WORDS)


def test_the_donor_equals_linuxs_hawaii_file(donor):
    need(LINUX)
    raw = subprocess.run(["zstd", "-dqc", LINUX], capture_output=True, check=True).stdout
    f = struct.unpack_from("<10I", raw)
    assert donor == raw[f[9]:f[9] + f[8]] + raw[f[6]:f[6] + f[5]]


@pytest.mark.parametrize("revision", (0x28, 0x3B))
def test_a_stopped_controller_gets_hawaiis_data_in_linuxs_order(candidate, donor, revision):
    code, log = run_task(candidate, revision)
    assert code == 1
    assert log == linux_sequence(donor)


def test_a_running_controller_is_left_alone(candidate):
    assert run_task(candidate, 0x28, running=1) == (1, [])


@pytest.mark.parametrize("revision", (0x13, 0x14, 0x27, 0x3C, 0x78))
def test_no_other_chip_receives_it(candidate, revision):
    assert run_task(candidate, revision) == (2, [])


def test_the_gate_accepts_hawaiis_data_and_refuses_bonaires(candidate):
    g = gate()
    g.check_chip_routing(candidate)
    broken = bytearray(candidate)
    base = need(BASE)
    for at, n in ((0x3419C8, 8), (0x3419D0, 4), (0x3419D8, 8), (0x3419E0, 4)):
        broken[at:at + n] = base[at:at + n]
    with pytest.raises(g.Refused, match="bonaire's microcode to revision 0x28"):
        g.check_chip_routing(bytes(broken))


def test_the_pointers_keep_their_relocations(candidate):
    import emulate_dump
    info = emulate_dump.pe_info(candidate)
    assert {0x343BC8, 0x343BD8} <= set(info["relocs"])
    s = info["sections"][-1]
    assert (s["name"], 0x10000 + s["va"], s["vsz"]) == (".mchwi", 0x88C000, PAIRS * 8 + WORDS * 4)


def test_the_hang_control_starts_the_controller_and_never_the_smc():
    """call/0068's control: PowerPlay passes this task and the stock SMC guard refuses the card."""
    path = os.path.join(RIG, "work", "candidates", "mc-only.sys")
    image, donor_bytes = need(path), need(os.path.join(GRAFT, DONOR))
    assert run_task(image, 0x28) == (1, linux_sequence(donor_bytes))
    assert (image[0xFA708], image[0xFA70E]) == (0x14, 0x28)
    gate().check_chip_routing(image)
