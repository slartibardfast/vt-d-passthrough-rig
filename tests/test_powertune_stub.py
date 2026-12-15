"""The Hawaii case stub, executed before it is grafted (plan/0012#the-ci-device-id-delta).

Hand-assembled bytes are the one thing in this project that must be *run* before they are trusted,
and unicorn is the harness's tool for it. The stub is built at a scratch address whose jump targets
are sentinels inside the mapping, then driven with a fake hwmgr for each DID.
"""
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import powertune_stub

uc = pytest.importorskip("unicorn")

BASE = 0x200000
SENTINEL = BASE + 0x300
HWMGR = BASE + 0x400
PRIV = BASE + 0x1000
STORE = 0x15C8


def run_stub(did):
    blob, tables, _ = powertune_stub.build(BASE, resume=SENTINEL, after=SENTINEL)
    u = uc.Uc(uc.UC_ARCH_X86, uc.UC_MODE_64)
    u.mem_map(BASE, 0x4000)
    u.mem_write(BASE, blob)
    u.mem_write(SENTINEL, b"\xf4")                 # hlt: reaching it stops the run
    u.mem_write(HWMGR, b"\x00" * 0x48 + struct.pack("<Q", PRIV))
    u.reg_write(uc.x86_const.UC_X86_REG_RCX, HWMGR)
    u.reg_write(uc.x86_const.UC_X86_REG_RAX, did)
    u.reg_write(uc.x86_const.UC_X86_REG_RSP, BASE + 0x800)
    try:
        u.emu_start(BASE, SENTINEL)
    except uc.UcError:
        pass
    stored = struct.unpack("<Q", u.mem_read(PRIV + STORE, 8))[0]
    return stored, tables


@pytest.mark.parametrize("did,which", [
    (0x67B0, "xt"), (0x67B8, "xt"),
    (0x67B1, "pro"), (0x67BA, "pro"),
])
def test_a_hawaii_did_gets_its_table(did, which):
    stored, tables = run_stub(did)
    assert stored == tables[which], (hex(did), hex(stored), tables)


@pytest.mark.parametrize("did", [0x67B9, 0x67BE])
def test_the_hawaii_gl_pair_keeps_the_existing_bonaire_table(did):
    stored, _ = run_stub(did)
    assert stored == powertune_stub.EXISTING_BONAIRE_TABLE


def test_another_ci_did_takes_the_original_path_untouched():
    stored, _ = run_stub(0x6640)
    assert stored == 0, "a non-Hawaii DID must not be given a table by the stub"


def test_the_tables_are_the_oracle_values_and_the_0x50_stride():
    blob, tables, _ = powertune_stub.build(BASE, resume=SENTINEL, after=SENTINEL)
    for name in ("xt", "pro"):
        off = tables[name] - BASE
        t = blob[off:off + 0x50]
        assert len(t) == 0x50
        assert t[:6] == bytes((1, 0x0F, 0xFD, 0x19, 5, 0x14))
        rc = struct.unpack_from("<15H", t, 16 + 30)
        assert rc[0] == 0x217 and rc[-1] == 0x2C9


@pytest.mark.parametrize("did", [0x67B0, 0x67B1, 0x67B9, 0x67BE])
def test_the_match_path_leaves_rbx_at_the_hwmgr_for_the_after_select_code(did):
    """Measured 2026-12-15 on the card: the match paths jumped to 0x12A7E3 without `mov rbx,rcx`,
    the chain's own first instruction, so `btrl [rbx+0x1F0]` there faulted with 0xc0000005 at
    ati2mtag+0x11a7e3 and the guard held the machine. The after-select code uses RBX as the hwmgr."""
    blob, _tables, _ = powertune_stub.build(BASE, resume=SENTINEL, after=SENTINEL)
    u = uc.Uc(uc.UC_ARCH_X86, uc.UC_MODE_64)
    u.mem_map(BASE, 0x4000)
    u.mem_write(BASE, blob)
    u.mem_write(SENTINEL, b"\xf4")
    u.mem_write(HWMGR, b"\x00" * 0x48 + struct.pack("<Q", PRIV))
    u.reg_write(uc.x86_const.UC_X86_REG_RCX, HWMGR)
    u.reg_write(uc.x86_const.UC_X86_REG_RBX, 0xDEADBEEF)
    u.reg_write(uc.x86_const.UC_X86_REG_RAX, did)
    u.reg_write(uc.x86_const.UC_X86_REG_RSP, BASE + 0x800)
    try:
        u.emu_start(BASE, SENTINEL)
    except uc.UcError:
        pass
    assert u.reg_read(uc.x86_const.UC_X86_REG_RBX) == HWMGR, hex(did)
