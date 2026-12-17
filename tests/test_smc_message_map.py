"""The SMC message map (plan/0013#the-smc-message-map).

smc-message-map.py finds every send-message routine (writes a message slot then waits on its
response slot), resolves the message ID and argument slot at every call site, matches IDs to the
Hawaii PPSMC_MSG_* names from radeon ppsmc.h and amdgpu smu7_ppsmc.h (fixtures/reg-names/
messages.tsv), and reports the wait primitive/arm, response handling and the caller chain to an
XPDM root from the xpdm map when it reaches the caller. This test pins the senders, the
firmware/DPM-path messages, the unnamed and unresolved cases, and the messages-table provenance.
"""
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "smc-message-map.py"
IMAGE = RIG / "work" / "rea" / "combined-ati2mtag.sys"
FIX = RIG / "fixtures" / "reg-names"
SHA = "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
KERNEL_TREE = Path("/home/dconnolly/linux-zen-patched/src/linux-7.2.15")


def test_messages_fixture_pins_the_ppsmc_names_and_provenance():
    rows = []
    with open(FIX / "messages.tsv") as f:
        f.readline()
        for line in f:
            val, name, header, lineno = line.rstrip("\n").split("\t")
            rows.append((int(val, 16), name, header, int(lineno)))
    by_val = {}
    for val, name, header, lineno in rows:
        by_val.setdefault(val, set()).add(name)
    assert by_val[0x41] == {"PPSMC_MSG_NoForcedLevel"}
    assert by_val[0x42] == {"PPSMC_MSG_ForceHigh"}
    assert by_val[0x104] == {"PPSMC_MSG_DPM_ForceState"}
    assert by_val[0x102] == {"PPSMC_MSG_DPM_Config"}
    assert by_val[0x162] == {"PPSMC_MSG_SCLKDPM_GetEnabledMask"}
    assert by_val[0x100] == {"PPSMC_MSG_Test"}
    # the value the two headers name differently keeps both names
    assert by_val[0x124] == {"PPSMC_MSG_UVD_DPM_Config", "PPSMC_MSG_LCLK_DPM_Config"}
    headers = {r[2] for r in rows}
    assert headers == {"radeon/ppsmc.h", "amd/pm/powerplay/inc/smu7_ppsmc.h"}


def test_messages_sources_match_headers_when_present():
    srcs = {}
    with open(FIX / "sources.tsv") as f:
        f.readline()
        for line in f:
            rel, sha, _n = line.rstrip("\n").split("\t")
            srcs[rel] = sha
    if not KERNEL_TREE.is_dir():
        pytest.skip("the kernel header tree is not on this machine")
    for rel in ("drivers/gpu/drm/radeon/ppsmc.h",
                "drivers/gpu/drm/amd/pm/powerplay/inc/smu7_ppsmc.h"):
        p = KERNEL_TREE / rel
        if not p.is_file():
            pytest.skip("the kernel header tree is not on this machine (absent: %s)" % rel)
        assert hashlib.sha256(p.read_bytes()).hexdigest() == srcs[rel], rel


@pytest.fixture(scope="module")
def mapped(tmp_path_factory):
    if not IMAGE.is_file():
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 %s) is absent; real driver images "
                    "are not committed" % SHA[:8])
    assert hashlib.sha256(IMAGE.read_bytes()).hexdigest() == SHA
    out = tmp_path_factory.mktemp("msg") / "smc-messages.tsv"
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
            site, sender, caller, mid, name, arg, arm, handling, chain, res = line.split("\t")
            rows.append({"site": site, "sender": sender, "caller": caller, "id": mid,
                         "name": name, "arg": arg, "arm": arm, "handling": handling,
                         "chain": chain, "res": res})
    return {"out": out, "comments": "\n".join(comments), "rows": rows}


def by_site(m, site):
    return [r for r in m["rows"] if r["site"] == site]


def test_each_sender_and_its_slots_are_pinned(mapped):
    c = mapped["comments"]
    assert "sender FUN_0012cb14 message slot 0x94 response slot 0x95" in c
    assert "sender FUN_001256f0 message slot 0x8b response slot 0x8c" in c
    assert "sender FUN_00129964 message slot 0x8b response slot 0x8c" in c
    assert "sender FUN_0011fbbc message slot 0x83 response slot 0x83" in c
    assert "sender FUN_0012bad4 message slot 0x94 response slot 0x95" in c
    # the wait primitives and response comparisons
    assert "mask 0xffff wanted 0x0" in c
    assert "mask 0xffffffff wanted 0x0" in c
    assert "mask 0xff00 wanted 0x0" in c
    assert "compares 0x1,0xff,0xfe" in c
    for sender in ("FUN_0012cb14", "FUN_001256f0", "FUN_00129964", "FUN_0011fbbc",
                   "FUN_0012bad4"):
        assert any(r["sender"] == sender for r in mapped["rows"]), sender


def test_call_sites_resolve_message_ids_and_names(mapped):
    hit = by_site(mapped, "0x10a298")[0]
    assert hit["sender"] == "FUN_0012bad4" and hit["caller"] == "FUN_0010a26c"
    assert hit["id"] == "0x104" and hit["name"] == "PPSMC_MSG_DPM_ForceState"
    assert "0xa4" in hit["arg"] and "SMC_MSG_ARG_0" in hit["arg"]
    assert hit["res"] == "resolved"
    # a simple thunk and the argument-query site
    assert by_site(mapped, "0xf1373")[0]["name"] == "PPSMC_MSG_DisableULV"
    assert by_site(mapped, "0xf5714")[0]["name"] == "PPSMC_MSG_RunningOnAC"
    q = by_site(mapped, "0x12cbef")[0]
    assert q["name"] == "PPSMC_MSG_SCLKDPM_GetEnabledMask" and q["sender"] == "FUN_0012cb14"


def test_messages_on_the_firmware_and_dpm_paths_are_pinned(mapped):
    names = {r["name"] for r in mapped["rows"]}
    for want in ("PPSMC_MSG_DPM_ForceState", "PPSMC_MSG_DPM_Config",
                 "PPSMC_MSG_SetEnabledLevels", "PPSMC_MSG_SetForcedLevels",
                 "PPSMC_MSG_NoForcedLevel", "PPSMC_MSG_DPM_Enable",
                 "PPSMC_MSG_DPM_Disable", "PPSMC_MSG_ResetToDefaults",
                 "PPSMC_MSG_RunningOnAC", "PPSMC_MSG_EnableThermalInterrupt",
                 "PPSMC_MSG_SwitchToInitialState", "PPSMC_MSG_Halt", "PPSMC_MSG_Resume"):
        assert want in names, want


def test_unnamed_ids_are_listed_as_unnamed(mapped):
    unnamed = [r for r in mapped["rows"] if r["name"] == "unnamed"]
    assert unnamed, "the map carries unnamed IDs"
    assert any(r["site"] == "0xf8f92" and r["id"] == "0x59" for r in unnamed)


def test_pdata_less_tail_jmp_thunks_are_listed(mapped):
    # the senders are also called from tiny thunks outside every .pdata range
    assert len(mapped["rows"]) == 207
    thunks = [r for r in mapped["rows"] if r["caller"].startswith("THUNK_")]
    assert len(thunks) == 48, len(thunks)
    hit = by_site(mapped, "0x12584d")[0]
    assert hit["caller"] == "THUNK_00125848"
    assert hit["id"] == "0x124"
    assert "PPSMC_MSG_UVD_DPM_Config" in hit["name"] and "PPSMC_MSG_LCLK_DPM_Config" in hit["name"]
    assert hit["res"] == "resolved"
    # a conditional-ID thunk (dl picks 0x14e or 0x14f) is listed unresolved with its reason
    cond = by_site(mapped, "0x12ceb6")[0]
    assert cond["caller"] == "THUNK_0012cea8"
    assert cond["res"].startswith("unresolved: ") and "varies by path" in cond["res"]
    # a computed-ID thunk (neg dl; sbb edx, edx; add edx, 0x155) carries its reason
    comp = by_site(mapped, "0x12d6d2")[0]
    assert comp["caller"] == "THUNK_0012d6c8" and "sbb edx, edx" in comp["res"]


def test_every_site_is_resolved_or_carries_a_reason(mapped):
    unresolved = [r for r in mapped["rows"] if r["res"].startswith("unresolved: ")]
    assert unresolved, "unresolved message-ID sites are listed with a reason"
    for r in mapped["rows"]:
        assert r["res"] == "resolved" or r["res"].startswith("unresolved: "), r
        assert r["arm"].startswith("wait-unequal -> PECI_WaitFor") and \
            "runtime-selected arm" in r["arm"]
        assert r["handling"].startswith("reads ")
        assert r["chain"] and ("not reached" in r["chain"] or r["chain"].startswith("root ")
                               or r["chain"].startswith("no xpdm map")), r["chain"]
    # a site whose ID comes through a dynamic register carries its reason
    dyn = by_site(mapped, "0xf60e8")[0]
    assert dyn["id"] == "-" and dyn["res"].startswith("unresolved: ")
