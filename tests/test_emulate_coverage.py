"""Basic-block, function and call-graph coverage in the emulation harness.

Harness(coverage=True) records the basic blocks executed, the functions they belong to (from the
image's .pdata), the taken edges and the taken call graph including each indirect call's resolved
target; write_coverage writes it to a TSV and diff_coverage reads two runs back and reports what
changed.

On the real candidates (stock stageE, r3, superset) the test drives the harness from HwInitialize
with the real VBIOS loaded and records where that run stops, then from the nearest entry the
harness can drive on the leakage/EVV path (FUN_001103a4, the caller that walks the dependency
arrays into FUN_00110294) to reach the cislands_hwmgr.c[6696] assert path and name the branch that
bypasses the patched table read. It pins the candidate image sha256s and skips with a named reason
when they are absent. COVERAGE-REACHABILITY.md carries the reading.
"""
import os
import struct
import subprocess
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import emulate
import leakage_stub

CANDIDATES = {
    "stock": ("work/rea/stageE-ati2mtag.sys",
              "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5"),
    "r3": ("work/candidates/ladder-r3.sys",
           "179eff4b192f89ea3dc3580b88ca6443bf4e48ee049d4794d30b36bbe185c961"),
    "superset": ("work/candidates/superset.sys",
                 "9e0eeaf1249a2a5c0916f7df7f8c4263718558078c6217d6a41f2f962a9db3f9"),
}
VBIOS = os.path.join(RIG, "290x-vbios.rom")
OUTDIR = os.path.join(RIG, "work", "maps")

HWINIT_RVA = 0x7a93d0          # HwInitialize, VIDEO_HW_INITIALIZATION_DATA+0x10
CONSUMER_CALLER_RVA = 0x1003a4  # FUN_001103a4: walks dependency arrays into FUN_00110294
CONSUMER_RVA = 0x100294         # FUN_00110294: the leakage/EVV table lookup and [6696] assert
ASSERT_FN_VA = 0xda64c          # the assert printer (VA: base 0x10000 + RVA 0xca64c)
PRIV_COUNT = 0x378


def synthetic_pe32plus_with_code(code, file_align=0x200, sect_align=0x1000):
    dos = bytearray(0x80)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x80)
    pe = bytearray(24 + 240)
    pe[0:4] = b"PE\0\0"
    struct.pack_into("<H", pe, 6, 1)
    struct.pack_into("<H", pe, 4 + 16, 240)
    opt = 24
    struct.pack_into("<H", pe, opt, 0x20B)
    struct.pack_into("<Q", pe, opt + 24, 0x140000000)
    struct.pack_into("<I", pe, opt + 32, sect_align)
    struct.pack_into("<I", pe, opt + 36, file_align)
    struct.pack_into("<I", pe, opt + 60, file_align)
    struct.pack_into("<I", pe, opt + 56, sect_align * 2)
    headers = bytearray(file_align)
    headers[0:len(dos)] = dos
    headers[0x80:0x80 + len(pe)] = pe
    h = bytearray(40)
    h[0:6] = b".text\0"
    struct.pack_into("<IIIIII", h, 8, file_align, sect_align, file_align, file_align, 0, 0)
    struct.pack_into("<I", h, 32, 0x60000020)
    headers[0x80 + 24 + 240:0x80 + 24 + 240 + 40] = h
    return bytes(headers) + code.ljust(file_align, b"\x90")


def synthetic_branchy_image():
    """Entry: if ecx == 0 jump to left; else call rax (= target, indirect) then ret."""
    base = 0x140001000
    entry = base
    left = base + 18
    target = base + 24
    code = bytearray()
    code += bytes.fromhex("83f900")           # cmp ecx, 0
    code += bytes.fromhex("740d")             # je left (+13)
    code += bytes.fromhex("48b8") + struct.pack("<Q", target)  # mov rax, target
    code += bytes.fromhex("ffd0")             # call rax (indirect)
    code += bytes.fromhex("c3")               # ret
    code += bytes.fromhex("b807000000")       # left: mov eax, 7
    code += bytes.fromhex("c3")               # ret
    code += bytes.fromhex("b82a000000")       # target: mov eax, 42
    code += bytes.fromhex("c3")               # ret
    return synthetic_pe32plus_with_code(bytes(code)), entry, left, target


def cov_harness(image, coverage=True):
    h = emulate.Harness(image, coverage=coverage)
    h.bind_imports()
    return h


def test_coverage_records_blocks_edges_and_indirect_call_targets(tmp_path):
    image, entry, left, target = synthetic_branchy_image()
    h = cov_harness(image)
    r = h.call_function(entry, rcx=0)
    assert r["reason"] == "returned" and r["regs"]["RAX"] == 7
    d1 = h.coverage_data()
    assert entry in d1["blocks"] and left in d1["blocks"] and target not in d1["blocks"]
    assert not d1["indirect"]
    p1 = tmp_path / "run-left.tsv"
    h.write_coverage(str(p1))

    h2 = cov_harness(image)
    r = h2.call_function(entry, rcx=1)
    assert r["reason"] == "returned" and r["regs"]["RAX"] == 42
    d2 = h2.coverage_data()
    assert target in d2["blocks"] and left not in d2["blocks"]
    # the indirect call's resolved target is the target function address
    assert any(t == target and kind == "indirect" for _f, _s, t, kind in d2["calls"])
    assert any(t == target for _f, _s, t in d2["indirect"])
    p2 = tmp_path / "run-right.tsv"
    h2.write_coverage(str(p2))

    # diff between the two runs names the blocks and the indirect call
    diff = emulate.diff_coverage(str(p1), str(p2))
    assert target in diff["blocks_added"]
    assert left in diff["blocks_removed"]
    assert any(c[2] == target for c in diff["calls_added"])
    text = emulate.coverage_diff_text(diff)
    assert "+blocks\t0x%x" % target in text
    assert "-blocks\t0x%x" % left in text
    # reading the emitted file back round-trips the sets
    back = emulate.read_coverage(str(p2))
    assert back["blocks"] == set(d2["blocks"])
    assert back["indirect"] == set(d2["indirect"])


def test_stop_at_and_coverage_do_not_change_the_harness_result():
    image, entry, left, target = synthetic_branchy_image()
    plain = cov_harness(image, coverage=False)
    cov = cov_harness(image, coverage=True)
    assert plain.call_function(entry, rcx=0)["regs"]["RAX"] == 7
    assert cov.call_function(entry, rcx=0)["regs"]["RAX"] == 7


def candidate_image(name):
    rel, sha = CANDIDATES[name]
    path = os.path.join(RIG, rel)
    if not os.path.exists(path):
        pytest.skip("%s candidate is absent (%s, sha256 %s); real driver images are not "
                    "committed" % (name, rel, sha))
    import hashlib
    assert hashlib.sha256(open(path, "rb").read()).hexdigest() == sha, \
        "%s is not the pinned candidate %s" % (path, sha)
    return path


def test_hwinitialize_coverage_stops_and_is_recorded_for_each_candidate(tmp_path):
    if not os.path.exists(VBIOS):
        pytest.skip("the real VBIOS 290x-vbios.rom (sha256 e185ed87...) is absent; the run is not faked")
    import hashlib
    assert hashlib.sha256(open(VBIOS, "rb").read()).hexdigest() == \
        "e185ed8722af6d47920ce35dab47d7ecf661141a2e6ec02ea9908bf8ea586440"
    emulate.load_vbios(open(VBIOS, "rb").read())   # the real VBIOS is loaded
    os.makedirs(OUTDIR, exist_ok=True)
    for name in ("stock", "r3", "superset"):
        path = candidate_image(name)
        image = open(path, "rb").read()
        h = cov_harness(image)
        rcx = emulate.SCRATCH_BASE
        h.write_bytes(rcx, bytes(0x4000))
        stopped = None
        try:
            h.call_function(0x10000 + HWINIT_RVA, rcx=rcx, instruction_cap=20000)
        except emulate.EmulationError as e:
            import unicorn.x86_const as xc
            stopped = (str(e), h.uc.reg_read(xc.UC_X86_REG_RIP))
        d = h.coverage_data()
        assert d["blocks"], name
        assert d["functions"], "function coverage from .pdata is empty for %s" % name
        out = os.path.join(OUTDIR, "coverage-%s-hwinits.tsv" % CANDIDATES[name][1][:8])
        h.write_coverage(out)
        assert os.path.exists(out)
        # the path to [6696] is not reached from HwInitialize: it stops at an unmapped read
        assert stopped is not None, "%s unexpectedly ran HwInitialize to completion" % name
        assert "unmapped" in stopped[0].lower()


def test_the_leakage_bypass_branch_is_named_from_the_reachable_entry(tmp_path):
    for name in ("stock", "r3", "superset"):
        path = candidate_image(name)
        image = open(path, "rb").read()
        # unfilled table: dependency array with one entry, id 0x10000 (not a key)
        h = cov_harness(image)
        hwmgr = emulate.SCRATCH_BASE
        priv = emulate.SCRATCH_BASE + 0x1000
        arr = emulate.SCRATCH_BASE + 0x2000
        h.write_bytes(emulate.SCRATCH_BASE, bytes(0x4000))
        h.write_bytes(hwmgr + 0x48, struct.pack("<Q", priv))
        h.write_bytes(hwmgr + 0x68, struct.pack("<Q", arr))
        h.write_bytes(arr, struct.pack("<I", 1))              # count = 1
        h.write_bytes(arr + 8, struct.pack("<I", 0x10000))    # the dependency id
        asserts = []
        h.stub_function(ASSERT_FN_VA, lambda uc: asserts.append(1) or 0)
        r = h.call_function(0x10000 + CONSUMER_CALLER_RVA, rcx=hwmgr, instruction_cap=200000)
        assert r["reason"] == "returned", r
        d = h.coverage_data()
        by = CANDIDATES[name][1][:8]
        out = os.path.join(OUTDIR, "coverage-%s-consumer.tsv" % by)
        h.write_coverage(out)
        assert os.path.exists(out)
        assert (0x10000 + CONSUMER_RVA) in d["functions"]
        # the lookup block 0x1102ab was bypassed: count [priv+0x378] == 0 took je 0x1102a9
        assert 0x1102ab not in d["blocks"]
        assert 0x1102d2 in d["blocks"]      # the assert comparison block ran
        # the call graph names the assert routine's entry, not the return site a stubbed
        # call would otherwise leave as the next block
        assert any(site == 0x110301 and tgt == ASSERT_FN_VA and kind == "direct"
                   for _f, site, tgt, kind in d["calls"])
        assert all(tgt != 0x110306 for _f, _s, tgt, _k in d["calls"])
        assert asserts, "%s: the unfilled table should reach the [6696] assert" % name


def test_a_filled_table_reads_the_lookup_block_and_clears_the_assert(tmp_path):
    path = candidate_image("r3")
    image = open(path, "rb").read()
    h = cov_harness(image)
    hwmgr = emulate.SCRATCH_BASE
    priv = emulate.SCRATCH_BASE + 0x1000
    arr = emulate.SCRATCH_BASE + 0x2000
    h.write_bytes(emulate.SCRATCH_BASE, bytes(0x4000))
    h.write_bytes(hwmgr + 0x48, struct.pack("<Q", priv))
    h.write_bytes(hwmgr + 0x68, struct.pack("<Q", arr))
    h.write_bytes(arr, struct.pack("<I", 1))
    h.write_bytes(arr + 8, struct.pack("<I", 0xFF01))       # an EVV key
    # the table the r3 fill stub writes into the private struct
    keys = [0xFF01 + i for i in range(len(leakage_stub.HAWAII_LEAKAGE))]
    h.write_bytes(priv + PRIV_COUNT, struct.pack("<H", len(keys)))
    h.write_bytes(priv + 0x37A, struct.pack("<%dH" % len(keys), *keys))
    h.write_bytes(priv + 0x38A,
                  struct.pack("<%dH" % len(keys), *leakage_stub.HAWAII_LEAKAGE))
    asserts = []
    h.stub_function(ASSERT_FN_VA, lambda uc: asserts.append(1) or 0)
    r = h.call_function(0x10000 + CONSUMER_CALLER_RVA, rcx=hwmgr, instruction_cap=200000)
    assert r["reason"] == "returned", r
    d = h.coverage_data()
    assert 0x1102ab in d["blocks"], "the table lookup block must run with the table filled"
    assert asserts == []
    assert struct.unpack("<I", h.uc.mem_read(arr + 8, 4))[0] == leakage_stub.HAWAII_LEAKAGE[0]
    diff = emulate.diff_coverage(
        os.path.join(OUTDIR, "coverage-%s-consumer.tsv" % CANDIDATES["stock"][1][:8]),
        h.coverage_data())
    # the filled run covers the lookup loop that the unfilled runs bypass
    assert 0x1102ab in diff["blocks_added"]
