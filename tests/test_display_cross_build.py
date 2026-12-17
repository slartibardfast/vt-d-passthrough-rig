"""The display-path cross-build match (plan/0013#the-display-path-cross-build-match).

display-cross-build.py locates the display DLL's DrvEnablePDEV, DrvEnableSurface and
DrvAssertMode through the image's DRVFN table, resolves the feature-bit dispatch wrappers on
Surface/AssertMode to their implementations, and locates the miniport's five mode IOCTL handlers
and the handlers for the private IOCTLs the display path issues. Each x64/x32 pair is compared as
a normalized basic-block sequence (calls, branches, returns, tail calls, IOCTL immediates).
The test pins every image by sha256, skips with a named reason when an input is absent, and
pins the generated table (first divergence or "no divergence found" with its block coverage).
The one exception is the display driver's x64/x32 source inlining differences; the mode handlers
are reported individually so MAP_VIDEO_MEMORY's no-divergence result is explicit.
"""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "display-cross-build.py"
X64_DISPLAY = RIG / "work" / "package" / "ati2dvag.dll"
X32_DISPLAY = RIG / "work" / "x86-twin" / "ati2dvag.dll"
X64_MINIPORT = RIG / "work" / "rea" / "stageE-ati2mtag.sys"
X32_MINIPORT = RIG / "work" / "rea" / "pack3-x86-ati2mtag.sys"
WIN7_X64 = RIG / "work" / "rea" / "win7-x64-atikmdag.sys"
WIN7_X86 = RIG / "work" / "rea" / "win7-x86-atikmdag.sys"
PACK = RIG.parent.parent / "xp64-driver-corpus" / "main" / "drivers" / "14-4-xp32-64-dd-ccc-pack3.exe"
MEMBER = "Packages/Drivers/Display/XP_INF/B166713/ati2dvag.dl_"

SHA = {
    "x64_display": "90cfb9af70613773ccb1fe9500681255e416e45abd431958ab63174767349b73",
    "x32_display": "c7eaa089f8e39f601cbd4387443799d6e24a7bfc19bac5c11377b3571c50c6eb",
    "x64_miniport": "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5",
    "x32_miniport": "22a46f3ae4897b140158119d0dc10f8bd23d6034921e48d41b6a8fd207bdef85",
    "win7_x64": "119c85492edca82731e23a261de39a72783713b01b89d8fa2f47400eb03c7c57",
    "win7_x86": "afdff78d61d1495bd51197cf26eb34f77871da0a13e9056de3776c9364fbc9a9",
}
PACK_SHA = "d081568289128b704b8f902d675cd85c767fd617111a524080784a145a0fb6b8"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def ensure_x32_display():
    if X32_DISPLAY.is_file():
        assert sha(X32_DISPLAY) == SHA["x32_display"], "unexpected x32 ati2dvag.dll bytes"
        return
    if not PACK.is_file():
        pytest.skip("the corpus pack 14-4-xp32-64-dd-ccc-pack3.exe (sha256 %s) is absent; "
                    "real driver images are not committed" % PACK_SHA[:8])
    assert sha(PACK) == PACK_SHA, "unexpected corpus pack bytes: %s" % sha(PACK)
    if shutil.which("7z") is None:
        pytest.skip("7z is not installed to extract %s (expected dll sha256 %s)"
                    % (MEMBER, SHA["x32_display"][:8]))
    out = X32_DISPLAY.parent
    out.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["7z", "e", "-y", "-o%s" % out, str(PACK), MEMBER],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    dl = out / "ati2dvag.dl_"
    r = subprocess.run([sys.executable, str(RIG / "szdd.py"), str(dl), str(X32_DISPLAY)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    dl.unlink(missing_ok=True)
    assert sha(X32_DISPLAY) == SHA["x32_display"]


def parse_table(text):
    comments = [l for l in text.splitlines() if l.startswith("#")]
    lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    header = lines[0].split("\t")
    rows = []
    for line in lines[1:]:
        parts = line.split("\t")
        assert len(parts) == len(header), line
        rows.append(dict(zip(header, parts)))
    return comments, header, rows


@pytest.fixture(scope="module")
def table(tmp_path_factory):
    for path, key in ((X64_DISPLAY, "x64_display"), (X64_MINIPORT, "x64_miniport"),
                      (X32_MINIPORT, "x32_miniport"), (WIN7_X64, "win7_x64"),
                      (WIN7_X86, "win7_x86")):
        if not path.is_file():
            pytest.skip("%s (sha256 %s) is absent; real driver images are not committed"
                        % (path, SHA[key]))
        assert sha(path) == SHA[key], "unexpected %s bytes" % path
    ensure_x32_display()
    out = tmp_path_factory.mktemp("display-cross-build") / "table.tsv"
    r = subprocess.run([sys.executable, str(TOOL), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    text = out.read_text()
    comments, header, rows = parse_table(text)
    return {"text": text, "comments": comments, "header": header,
            "rows": {r["routine"]: r for r in rows}}


def test_images_are_pinned_and_the_drvfn_tables_are_found(table):
    joined = "\n".join(table["comments"])
    assert "x64 display" in joined and SHA["x64_display"] in joined
    assert "x32 display" in joined and SHA["x32_display"] in joined
    assert "x64 miniport" in joined and SHA["x64_miniport"] in joined
    assert "x32 miniport" in joined and SHA["x32_miniport"] in joined
    assert "DRVFN tables: x64 0x89800 (34 entries), x32 0x5aa80 (34 entries)" in joined
    assert "normalized structural tokens" in joined
    assert "value computation and return values are NOT compared" in joined
    for row in table["rows"].values():
        assert row["win7"].startswith("win7-x64: ")
        assert "0x" in row["x64_va"] and "0x" in row["x32_va"]
    # Win7 14.4 is WDDM atikmdag; neither file carries an XPDM DRVFN table
    for key, side in (("win7_x64", "win7-x64"), ("win7_x86", "win7-x86")):
        assert SHA[key] in joined
        assert any(side + ": no comparable routine: no DRVFN table" in l
                   for l in table["comments"]), side
    assert "win7-x64: no comparable routine" in joined
    assert "win7-x86: no comparable routine" in joined


def test_display_dll_routines_and_counterparts(table):
    pdev = table["rows"]["DrvEnablePDEV"]
    assert pdev["x64_entry"] == "0x6ee00" and pdev["x64_va"] == "0x6ee00"
    assert pdev["x32_entry"] == "0x4f6a8" and pdev["x32_va"] == "0x4f6a8"
    assert pdev["blocks_x64"] == "38" and pdev["blocks_x32"] == "17"
    assert pdev["blocks_matched"] == "14"
    assert pdev["divergence"] == "insert"
    assert pdev["first_divergent_x64"] == "0x6ee00 JCC"
    assert pdev["first_divergent_x32"] == "0x4f6a8 CALL:internal"
    for code in ("0x232000", "0x232204", "0x232260", "0x232358"):
        assert code in pdev["ioctls_x64"].split(",")
        assert code in pdev["ioctls_x32"].split(",")

    surf = table["rows"]["DrvEnableSurface"]
    assert "wrapper 0x7b200/0x5501e feature path" in surf["role"]
    assert surf["x64_entry"] == "0x7b200" and surf["x32_entry"] == "0x5501e"
    assert surf["x64_va"] == "0x6f680" and surf["x32_va"] == "0x4f35c"
    assert surf["blocks_x64"] == "24" and surf["blocks_x32"] == "16"
    assert surf["blocks_matched"] == "11"
    assert surf["first_divergent_x64"] == "0x6f6f6 CALL:internal"
    assert surf["first_divergent_x32"] == "0x4f396 CALL:internal"
    joined = "\n".join(table["comments"])
    assert ("# DrvEnableSurface wrappers dispatch on a feature bit: x64 0x7b200 taken->0x6f680 "
            "else->0x33de0; x32 0x5501e taken->0x4f35c else->0x28b28") in joined
    assert ("# DrvEnableSurface base path x64 0x33de0 vs x32 0x28b28: blocks 25/14 matched 8; "
            "first divergence insert: x64 0x33de0 JCC | x32 0x28b28 CALL:internal") in joined

    am = table["rows"]["DrvAssertMode"]
    assert "wrapper 0x7b4c0/0x550c2 feature path" in am["role"]
    assert am["x64_entry"] == "0x7b4c0" and am["x32_entry"] == "0x550c2"
    assert am["x64_va"] == "0x6f880" and am["x32_va"] == "0x4f5bc"
    assert am["blocks_x64"] == "25" and am["blocks_x32"] == "15"
    assert am["blocks_matched"] == "11"
    assert am["first_divergent_x64"] == "0x6f939 JCC"
    assert am["first_divergent_x32"] == "0x4f628 CALL:internal"
    assert ("# DrvAssertMode wrappers dispatch on a feature bit: x64 0x7b4c0 taken->0x6f880 "
            "else->0x49330; x32 0x550c2 taken->0x4f5bc else->0x3802c") in joined
    assert ("# DrvAssertMode base path x64 0x49330 vs x32 0x3802c: blocks 83/55 matched 23; "
            "first divergence delete: x64 0x49330 JCC | x32 0x3802c CALL:internal") in joined


def test_miniport_mode_ioctl_handlers_states_divergence_or_coverage(table):
    rows = table["rows"]
    avail = rows["IOCTL_VIDEO_QUERY_AVAIL_MODES"]
    assert avail["x64_va"] == "0x7c0240" and avail["x32_va"] == "0x5995c6"
    assert (avail["blocks_x64"], avail["blocks_x32"], avail["blocks_matched"]) == ("8", "8", "8")
    assert avail["divergence"] == "none" and avail["detail"] == "no divergence found"
    assert avail["ioctls_x64"] == "0x230400" and avail["ioctls_x32"] == "0x230400"

    num = rows["IOCTL_VIDEO_QUERY_NUM_AVAIL_MODES"]
    assert num["x64_va"] == "0x7c02f0" and num["x32_va"] == "0x59963e"
    assert (num["blocks_x64"], num["blocks_x32"], num["blocks_matched"]) == ("8", "10", "8")
    assert num["divergence"] == "insert"
    assert num["first_divergent_x64"] == "0x7c032b CALL:internal"
    assert num["first_divergent_x32"] == "0x59966b CALL:internal"

    cur = rows["IOCTL_VIDEO_SET_CURRENT_MODE"]
    assert cur["x64_va"] == "0x7c03a0" and cur["x32_va"] == "0x5996be"
    assert (cur["blocks_x64"], cur["blocks_x32"], cur["blocks_matched"]) == ("10", "10", "10")
    assert cur["divergence"] == "none" and cur["detail"] == "no divergence found"

    # The MAP_VIDEO_MEMORY path is the explicit "no divergence found with its coverage" case.
    mapr = rows["IOCTL_VIDEO_MAP_VIDEO_MEMORY"]
    assert mapr["x64_va"] == "0x7bf590" and mapr["x32_va"] == "0x598d9c"
    assert mapr["blocks_x64"] == mapr["blocks_x32"] == mapr["blocks_matched"] == "14"
    assert mapr["divergence"] == "none" and mapr["detail"] == "no divergence found"
    assert mapr["first_divergent_x64"] == "-" and mapr["first_divergent_x32"] == "-"

    share = rows["IOCTL_VIDEO_SHARE_VIDEO_MEMORY"]
    assert share["x64_va"] == "0x7bf790" and share["x32_va"] == "0x599c08"
    assert (share["blocks_x64"], share["blocks_x32"], share["blocks_matched"]) == ("11", "11", "11")
    assert share["divergence"] == "none" and share["detail"] == "no divergence found"


def test_display_path_private_ioctls_name_the_divergent_miniport_handlers(table):
    rows = table["rows"]

    def get(code):
        return rows["display-issued IOCTL 0x%x" % code]

    p000 = get(0x232000)
    assert p000["x64_va"] == "0x7c0b10" and p000["x32_va"] == "0x599cd8"
    assert (p000["blocks_x64"], p000["blocks_x32"], p000["blocks_matched"]) == ("62", "59", "58")
    assert p000["divergence"] == "insert"
    assert p000["first_divergent_x64"] == "0x7c0b73 CALL:VideoPortLogError"
    assert p000["first_divergent_x32"] == "0x599d25 JMP"

    p134 = get(0x232134)
    assert p134["x64_va"] == "0x7bcbe0" and p134["x32_va"] == "0x5969b6"
    assert (p134["blocks_x64"], p134["blocks_x32"], p134["blocks_matched"]) == ("12", "6", "6")
    assert p134["divergence"] == "delete"
    assert p134["first_divergent_x64"] == "0x7bcc46 CALL:internal"
    assert p134["first_divergent_x32"] == "0x5969e1 RET"

    p204 = get(0x232204)
    assert p204["x64_va"] == "0x7c2120" and p204["x32_va"] == "0x59a91e"
    assert (p204["blocks_x64"], p204["blocks_x32"], p204["blocks_matched"]) == ("29", "28", "28")
    assert p204["divergence"] == "delete"
    assert p204["first_divergent_x64"] == "0x7c2193 JCC"
    assert p204["first_divergent_x32"] == "0x59aa3b RET"

    p260 = get(0x232260)
    assert p260["x64_va"] == "0x7c4d00" and p260["x32_va"] == "0x59d744"
    assert (p260["blocks_x64"], p260["blocks_x32"], p260["blocks_matched"]) == ("8", "7", "7")
    assert p260["divergence"] == "delete"
    assert p260["first_divergent_x64"] == "0x7c4d00 CALL:internal"
    assert p260["first_divergent_x32"] == "0x59d744 CALL:internal"

    p33c = get(0x23233c)
    assert p33c["x64_va"] == "0x7c2650" and p33c["x32_va"] == "0x59ab9c"
    assert (p33c["blocks_x64"], p33c["blocks_x32"], p33c["blocks_matched"]) == ("10", "10", "9")
    assert p33c["divergence"] == "insert"
    assert p33c["first_divergent_x64"] == "0x7c26a6 RET"
    assert p33c["first_divergent_x32"] == "0x59abe9 JMP"

    p358 = get(0x232358)
    assert p358["x64_va"] == "0x7be120" and p358["x32_va"] == "0x5980f8"
    assert (p358["blocks_x64"], p358["blocks_x32"], p358["blocks_matched"]) == ("46", "40", "40")
    assert p358["divergence"] == "delete"
    assert p358["first_divergent_x64"] == "0x7be360 JCC"
    assert p358["first_divergent_x32"] == "0x59825c CALL:VideoPortSetRegistryParameters"
    # These six are the private IOCTLs the PDEV/Surface/AssertMode paths issue; the table
    # names each one's miniport handler and its first divergent block.
    assert {r for r in rows if r.startswith("display-issued IOCTL")} == {
        "display-issued IOCTL 0x232000", "display-issued IOCTL 0x232134",
        "display-issued IOCTL 0x232204", "display-issued IOCTL 0x232260",
        "display-issued IOCTL 0x23233c", "display-issued IOCTL 0x232358"}
