"""The register-access census (plan/0013#the-register-access-census).

register-census.py discovers the image's register accessors from the PECI assert strings and the
wrapper shapes, resolves each call site's space/offset/index by local constant propagation, lists
the byte-search occurrences of the named SMC-indirect/SRAM address constants (code immediate vs
data word), and lists the PowerPlay family-bracket comparisons (0x14, 0x28, 0x78, 0x79). Names
come from fixtures/reg-names/, built from the kernel headers with their paths and sha256s.

This test pins the record's counts on combined-ati2mtag.sys by sha256 and skips with a named
reason when the image (or, for the provenance check, the kernel tree) is absent.
"""
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "register-census.py"
IMAGE = RIG / "work" / "rea" / "combined-ati2mtag.sys"
FIX = RIG / "fixtures" / "reg-names"
SHA = "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
KERNEL_DRM = Path("/home/dconnolly/linux-zen-patched/src/linux-7.2.15/drivers/gpu/drm")


def fixture_names():
    out = {}
    with open(FIX / "names.tsv") as f:
        f.readline()
        for line in f:
            space, val, name, src, ln = line.rstrip("\n").split("\t")
            out[(space, int(val, 16), name)] = (src, int(ln))
    return out


def test_fixtures_carry_the_header_table_and_provenance():
    names = fixture_names()
    for key in [
        ("cik", 0x3F800, "FIRMWARE_FLAGS"),
        ("ix", 0x3F800, "FIRMWARE_FLAGS"),
        ("cik", 0x80000370, "SMC_PC_C"),
        ("ix", 0x80000370, "SMC_PC_C"),
        ("cik", 0x80000004, "SMC_SYSCON_CLOCK_CNTL_0"),
        ("mm", 0x80, "SMC_IND_INDEX"),
        ("mm", 0x81, "SMC_IND_DATA"),
        ("mm", 0x90, "SMC_IND_ACCESS_CNTL"),
        ("mm", 0x94, "SMC_MESSAGE_0"),
        ("mm", 0x95, "SMC_RESP_0"),
        ("sram", 0x20100, "SMC_SRAM_FIRMWARE_BOUNDARY"),
    ]:
        assert key in names, key
        src, ln = names[key]
        assert src and ln > 0
    slots = {}
    with open(FIX / "slots.tsv") as f:
        f.readline()
        for line in f:
            slot, ap, sname, aname, _mm, _cik = line.rstrip("\n").split("\t")
            slots[int(slot, 16)] = (int(ap, 16), sname, aname)
    assert slots[0x80] == (0x200, "SMC_IND_INDEX", "SMC_IND_INDEX_0")
    assert slots[0x81] == (0x204, "SMC_IND_DATA", "SMC_IND_DATA_0")
    assert slots[0x90] == (0x240, "SMC_IND_ACCESS_CNTL", "SMC_IND_ACCESS_CNTL")
    assert slots[0x94] == (0x250, "SMC_MESSAGE_0", "SMC_MESSAGE_0")
    assert slots[0x95] == (0x254, "SMC_RESP_0", "SMC_RESP_0")
    with open(FIX / "sources.tsv") as f:
        f.readline()
        rows = [l.rstrip("\n").split("\t") for l in f]
    assert len(rows) == 11, "the eleven listed kernel sources must all be recorded"
    for rel, sha, n in rows:
        assert rel.startswith("drivers/gpu/drm/")
        assert len(sha) == 64 and int(n) > 0


def test_fixture_sources_match_the_kernel_headers_when_present():
    with open(FIX / "sources.tsv") as f:
        f.readline()
        rows = [l.rstrip("\n").split("\t") for l in f]
    tree = KERNEL_DRM.parents[2]
    missing = [rel for rel, _s, _n in rows if not (tree / rel).is_file()]
    if missing:
        pytest.skip("the kernel header tree is not on this machine (absent: %s)" % missing[0])
    for rel, sha, _n in rows:
        assert hashlib.sha256((tree / rel).read_bytes()).hexdigest() == sha, rel


@pytest.fixture(scope="module")
def census(tmp_path_factory):
    if not IMAGE.is_file():
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 %s) is absent; real driver images "
                    "are not committed" % SHA[:8])
    assert hashlib.sha256(IMAGE.read_bytes()).hexdigest() == SHA
    out = tmp_path_factory.mktemp("regs") / "regs.tsv"
    r = subprocess.run([sys.executable, str(TOOL), "--image", str(IMAGE), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    comments, rows = [], []
    for line in out.read_text().splitlines():
        if line.startswith("#"):
            comments.append(line)
        elif line.startswith("site\t"):
            continue
        elif line:
            site, fn, access, space, off, name, res = line.split("\t")
            rows.append({"site": site, "function": fn, "access": access, "space": space,
                         "offset": off, "name": name, "res": res})
    return {"text": out.read_text(), "comments": "\n".join(comments), "rows": rows}


def test_header_states_the_table_and_the_discovered_accessors(census):
    c = census["comments"]
    assert "# table fixtures/reg-names/names.tsv sha256 " in c
    assert "# table fixtures/reg-names/slots.tsv sha256 " in c
    assert "# table fixtures/reg-names/sources.tsv sha256 " in c
    assert "# slot-table 0x80 -> aperture 0x200 SMC_IND_INDEX_0" in c
    assert "# slot-table 0x94 -> aperture 0x250 SMC_MESSAGE_0" in c
    assert "# accessor FUN_000e84fc read-indirect" in c
    assert "# accessor FUN_000e8524 write-indirect" in c
    assert "# accessor FUN_000e8358 slot-read" in c
    assert "# accessor FUN_000e83b0 slot-write" in c
    assert "# accessor FUN_000e8444 wait-on-register" in c


def test_smc_pc_c_has_three_sites_one_code_immediate(census):
    hits = [r for r in census["rows"] if r["name"] == "SMC_PC_C"
            and r["access"] in ("code-immediate", "data-word")]
    assert len(hits) == 3, [(r["site"], r["access"]) for r in hits]
    code = [r for r in hits if r["access"] == "code-immediate"]
    assert len(code) == 1
    assert code[0]["site"] == "0x12baae" and code[0]["function"] == "FUN_0012ba84"
    data = sorted(r["site"] for r in hits if r["access"] == "data-word")
    assert data == ["0x215c78", "0x225848"]


def test_firmware_flags_has_seven_sites_one_code_immediate(census):
    hits = [r for r in census["rows"] if r["name"] == "FIRMWARE_FLAGS"
            and r["access"] in ("code-immediate", "data-word")]
    assert len(hits) == 7, [(r["site"], r["access"]) for r in hits]
    code = [r for r in hits if r["access"] == "code-immediate"]
    assert len(code) == 1
    assert code[0]["site"] == "0x10a485" and code[0]["function"] == "FUN_0010a460"
    assert sum(1 for r in hits if r["access"] == "data-word") == 6


def test_the_20100_boundary_has_25_sites_one_code_immediate(census):
    hits = [r for r in census["rows"] if r["name"] == "SMC_SRAM_FIRMWARE_BOUNDARY"
            and r["access"] in ("code-immediate", "data-word")]
    assert len(hits) == 25, len(hits)
    code = [r for r in hits if r["access"] == "code-immediate"]
    assert len(code) == 1
    assert code[0]["site"] == "0x12babb" and code[0]["function"] == "FUN_0012ba84"
    assert sum(1 for r in hits if r["access"] == "data-word") == 24


def test_the_predicate_reads_clock_cntl_then_smc_pc_c(census):
    rows = [r for r in census["rows"]
            if r["function"] == "FUN_0012ba84" and r["access"] == "read-indirect"]
    rows.sort(key=lambda r: int(r["site"], 16))
    assert len(rows) == 2, rows
    assert rows[0]["site"] == "0x12ba99"
    assert rows[0]["offset"] == "0x80000004"
    assert rows[0]["name"] == "SMC_SYSCON_CLOCK_CNTL_0"
    assert rows[0]["space"] == "SMC"
    assert rows[1]["site"] == "0x12bab5"
    assert rows[1]["offset"] == "0x80000370"
    assert rows[1]["name"] == "SMC_PC_C"
    assert rows[0]["res"] == "resolved" and rows[1]["res"] == "resolved"


def test_firmware_start_writes_and_waits_on_firmware_flags(census):
    rows = [r for r in census["rows"]
            if r["function"] == "FUN_0010a460" and r["access"] == "write-then-wait"]
    assert len(rows) == 1
    assert rows[0]["offset"] == "0x3f800" and rows[0]["name"] == "FIRMWARE_FLAGS"
    assert rows[0]["space"] == "SMC" and rows[0]["site"] == "0x10a498"


def test_message_slots_resolve_to_names_and_apertures(census):
    rows = [r for r in census["rows"] if r["function"] == "FUN_0012bad4"]
    by_access = {}
    for r in rows:
        by_access.setdefault(r["access"], []).append(r)
    sw = by_access["slot-write"][0]
    assert sw["offset"] == "0x94" and "SMC_MESSAGE_0" in sw["name"]
    assert "0x250" in sw["name"]
    wu = by_access["wait-unequal"][0]
    assert wu["offset"] == "0x95" and "SMC_RESP_0" in wu["name"]
    sr = by_access["slot-read"][0]
    assert sr["offset"] == "0x95" and "SMC_RESP_0" in sr["name"] and "0x254" in sr["name"]


def test_family_value_readers_are_listed(census):
    rows = [r for r in census["rows"] if r["access"] == "family-compare"]
    values = {r["offset"] for r in rows}
    assert values == {"0x14", "0x28", "0x78", "0x79"}
    # the upload guards in the combined image: [0x14,0x28) and the widened [0x14,0x79)
    g1 = sorted(r["offset"] for r in rows if r["function"] == "FUN_0010b0a0")
    assert g1 == ["0x14", "0x28"]
    assert all("[rbx + 8]" in r["res"] for r in rows if r["function"] == "FUN_0010b0a0")
    g2 = sorted(r["offset"] for r in rows if r["function"] == "FUN_0010f8b4")
    assert g2 == ["0x14", "0x79"]
    assert any(r["offset"] == "0x78" for r in rows)
    assert any(r["offset"] == "0x79" for r in rows)


def test_unresolved_sites_are_listed_with_a_reason_never_dropped(census):
    unresolved = [r for r in census["rows"] if r["res"].startswith("unresolved: ")]
    assert unresolved, "the census dropped its unresolved sites"
    for r in unresolved[:20]:
        assert len(r["res"]) > len("unresolved: ")
    # the slot accessor and indirect-pair call sites are all present either resolved or with a
    # reason; none silently vanish
    for access in ("slot-read", "slot-write", "read-indirect", "write-indirect"):
        rows = [r for r in census["rows"] if r["access"] == access]
        assert rows, access
        for r in rows:
            assert r["res"] == "resolved" or "unresolved" in r["res"], r


def test_tail_jmp_sites_and_branch_merged_spaces_are_named(census):
    sites = {r["site"]: r for r in census["rows"]}
    # tail-jmp calls into the accessors are enumerated too (not only `call` sites)
    for site, access in (("0x1204df", "slot-write"), ("0x12045d", "slot-write"),
                         ("0x11ff40", "slot-read"), ("0x10955a", "write-indirect")):
        assert site in sites, "tail-jmp site %s dropped" % site
        assert sites[site]["access"] == access, sites[site]
    # FUN_0012b09c reaches the same call with edx 0x80 (SMC) or 0x3280 (other) by path: the
    # space is unresolved by path rather than labelled from the linear neighbour
    row = sites["0x12b138"]
    assert row["space"] == "unresolved", row
    assert "unresolved" in row["res"] and "varies by path" in row["res"], row["res"]
    # an index that resolves while the space does not is not reported as plain resolved
    row = sites["0x12cc07"]
    assert row["offset"] == "0x80000068"
    assert "unresolved space" in row["res"], row["res"]
    # a constant written once before a branch dominates the call and still resolves
    row = sites["0x12c740"]
    assert row["access"] == "slot-write" and row["offset"] == "0x3280"
    assert row["res"] == "resolved", row
    row = sites["0x11a834"]
    assert row["space"] == "SMC" and row["offset"] == "0xc030006c"
    assert row["name"] == "CG_FDO_CTRL2" and row["res"] == "resolved", row
    row = sites["0x125e6a"]
    assert row["space"] == "SMC" and row["offset"] == "0xe0300218" and row["res"] == "resolved"
