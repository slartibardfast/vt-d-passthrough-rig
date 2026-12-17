"""The XPDM entry-point map (plan/0013#the-xpdm-entry-point-map).

xpdm-map.py reads a miniport image's DriverEntry, the VIDEO_HW_INITIALIZATION_DATA it builds, and
the callback-registration call sites, then tags every function reachable from each root with its
XPDM run context. This test pins the roots on combined-ati2mtag.sys by sha256: the ten callback
pointers of the initialization structure, the system-thread start routine +0x43cf0 (Tid 412's
thread) and who creates it, the context of the ring consumer at +0x600880 and of the wait at
+0x4c654. It skips with a named reason when the candidate image is absent.
"""
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "xpdm-map.py"
IMAGE = RIG / "work" / "rea" / "combined-ati2mtag.sys"
SHA = "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"

# field -> (init-struct offset, pointer RVA, context tag)
CALLBACKS = {
    "HwFindAdapter": (0x08, 0x7a9270, "passive call from VideoPort"),
    "HwInitialize": (0x10, 0x7a93d0, "passive call from VideoPort"),
    "HwInterrupt": (0x18, 0x2ab50, "ISR (DIRQL)"),
    "HwStartIO": (0x20, 0x7a9500, "passive call from VideoPort"),
    "HwResetHw": (0x30, 0xb2d0, "passive call from VideoPort"),
    "HwTimer": (0x38, 0x2b360, "DPC (DISPATCH_LEVEL)"),
    "HwSetPowerState": (0x48, 0x7aa650, "passive call from VideoPort"),
    "HwGetPowerState": (0x50, 0x7aa540, "passive call from VideoPort"),
    "HwGetVideoChildDescriptor": (0x58, 0x7aa900, "passive call from VideoPort"),
    "HwQueryInterface": (0x60, 0x7aaab0, "passive call from VideoPort"),
}


@pytest.fixture(scope="module")
def mapped(tmp_path_factory):
    if not IMAGE.is_file():
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 %s) is absent; real driver images "
                    "are not committed" % SHA[:8])
    digest = hashlib.sha256(IMAGE.read_bytes()).hexdigest()
    assert digest == SHA, "unexpected combined-ati2mtag.sys bytes: %s" % digest
    out = tmp_path_factory.mktemp("xpdm") / "xpdm.tsv"
    r = subprocess.run([sys.executable, str(TOOL), "--image", str(IMAGE), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    text = out.read_text()
    comments = [l for l in text.splitlines() if l.startswith("#")]
    header = text.splitlines()[0] if text else ""
    rows = []
    for line in text.splitlines():
        if not line or line.startswith("#") or line.startswith("address\t"):
            continue
        addr, name, ctx, root, ev = line.split("\t", 4)
        rows.append({"address": addr, "name": name, "context": ctx, "root": root,
                     "evidence": ev})
    return {"text": text, "comments": comments, "header": header, "rows": rows,
            "out": str(out)}


def rows_at(m, rva):
    want = "+0x%x" % rva
    return [r for r in m["rows"] if r["address"] == want]


def test_the_init_structure_reproduces_ten_callback_pointers(mapped):
    comments = "\n".join(mapped["comments"])
    assert "VIDEO_HW_INITIALIZATION_DATA" in comments
    assert "VideoPortInitialize@+0x7a9210" in comments
    for name, (off, rva, ctx) in CALLBACKS.items():
        assert "# init-struct +0x%02x %-26s +0x%x" % (off, name, rva) in comments, name
        hit = [r for r in rows_at(mapped, rva) if r["name"] == name]
        assert hit, "no map row names %s at +0x%x" % (name, rva)
        assert hit[0]["context"] == ctx, (name, hit[0])
        assert hit[0]["root"] == "VIDEO_HW_INITIALIZATION_DATA+0x%02x" % off
    # the four fields this driver leaves unset are reported unset, not invented
    for field in ("HwStartDma", "HwLegacyResourceList", "HwChildDeviceExtensionSize"):
        assert any(" %s " % field in l and "(unset)" in l for l in mapped["comments"]), field


def test_thread_start_43cf0_is_a_system_thread_root_and_says_who_creates_it(mapped):
    hit = rows_at(mapped, 0x43cf0)
    assert hit, "no row at +0x43cf0"
    row = hit[0]
    assert row["context"] == "system thread (PASSIVE_LEVEL)"
    assert "PsCreateSystemThread@+0x45349" in row["root"]
    ev = row["evidence"]
    assert "+0x45349" in ev and "sub_44f60" in ev, ev
    assert "+0x45320" in ev, "the lea that loads the StartRoutine is the evidence"


def test_the_wait_4c654_is_in_the_system_thread_context(mapped):
    # the wait site +0x4c654 is the return after the call at +0x4c64f; the call's target is the
    # function at +0x4c2f0, called from +0x4c63d, both reached only from +0x43cf0
    wait_callee = rows_at(mapped, 0x4c2f0)
    assert wait_callee, "no row for the wait function +0x4c2f0"
    assert any("(return +0x4c654)" in r["evidence"] for r in wait_callee), wait_callee[0]["evidence"]
    for r in wait_callee:
        assert r["context"] == "system thread (PASSIVE_LEVEL)"
        assert "PsCreateSystemThread@+0x45349" in r["root"]
    caller = rows_at(mapped, 0x4c63d)
    assert caller and caller[0]["context"] == "system thread (PASSIVE_LEVEL)"
    assert "falls through from +0x4c5b6" in caller[0]["evidence"]


def test_the_ring_consumer_600880_is_in_the_system_thread_context(mapped):
    ring_rows = [r for r in mapped["rows"] if "references ring +0x600880" in r["evidence"]]
    assert ring_rows, "no map row names the ring +0x600880 consumer"
    for r in ring_rows:
        assert r["address"] == "+0x43d38", r
        assert r["context"] == "system thread (PASSIVE_LEVEL)"
        assert "PsCreateSystemThread@+0x45349" in r["root"]
    # the thread body waits on its event and touches the ring in the same function
    ev = rows_at(mapped, 0x43d38)[0]["evidence"]
    assert "references ring +0x600880" in ev
    assert "KeWaitForSingleObject@+0x44dcf" in ev, ev


def test_multi_context_functions_carry_both_tags(mapped):
    # the assertion helper sub_4c60 is called from ISR, DPC and passive callbacks alike
    seen = {r["context"] for r in rows_at(mapped, 0x4c60)}
    assert "ISR (DIRQL)" in seen
    assert "DPC (DISPATCH_LEVEL)" in seen
    assert "passive call from VideoPort" in seen


def test_unresolved_registrations_and_absent_imports_are_named_not_dropped(mapped):
    comments = "\n".join(mapped["comments"])
    assert "unresolved PsCreateSystemThread at +0x8376 in sub_8260" in comments
    assert "unresolved VideoPortSynchronizeExecution at +0x8e31" in comments
    assert "import absent: VideoPortQueueDpc" in comments
    assert "import absent: VideoPortStartTimer" in comments
    # resolved registrations: 0x81a0 (second static start routine) and the DPC routines
    assert rows_at(mapped, 0x81a0)[0]["context"] == "system thread (PASSIVE_LEVEL)"
    for dpc in (0x8c40, 0x9430, 0x73e0, 0x21d40):
        assert rows_at(mapped, dpc)[0]["context"] == "DPC (DISPATCH_LEVEL)", hex(dpc)
