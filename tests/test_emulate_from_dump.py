"""Emulation seeded from a hang dump (plan/0013#emulation-seeded-from-a-dump).

Reads the kd-cycle-03 hang dump: QEMU ELF core PT_LOAD guest physical memory, QEMU notes for
the CR3 page-table walk, Volatility's loaded-module/thread lists (the same walk, reused), the
loaded ati2mtag image matched against on-disk candidates, the driver globals/device-extension
region/KEVENT at +0x5bc580/ring, and the four driver thread contexts from the KTHREAD stack
fields. Resuming Tid 412 at its KeWaitForSingleObject call site with the SMC model carried over
and silent ends deadlock on +0x5bc580; a running/ok (and fail/unknown/busy) model answers the
ring consumer and the wait returns. The real dump (3.2 GB) is not committed and the test skips
with a named reason when absent or when Volatility is unavailable.
"""
import hashlib
import os
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import emulate_dump as ed

DUMP = os.path.join(RIG, "work", "runs", "kd-cycle-03-20261213T184320Z", "hang-dump.elf")
DUMP_SHA = "cf41d955318d7afcf5949f271b92916db834353959bc37c6ab0e4ebe55ba33f6"
MODULE_BASE = 0xFFFFFADFAAED4000
MODULE_SIZE = 0x87C000


@pytest.fixture(scope="module")
def result():
    if not os.path.exists(DUMP):
        pytest.skip("the kd-cycle-03 hang dump %s (sha256 %s) is absent; real dumps are not "
                    "committed" % (DUMP, DUMP_SHA))
    sha_side = DUMP + ".sha256"
    if os.path.exists(sha_side):
        assert open(sha_side).read().split()[0] == DUMP_SHA
    if not (os.path.exists(ed.VOL_PY) and os.path.exists(ed.VOL_PY_PATH)):
        pytest.skip("Volatility 2.6.1 is not installed at the recorded paths; the module/thread "
                    "list is not faked")
    return ed.analyze(DUMP)


def test_core_page_walk_finds_the_loaded_driver_and_build(result):
    assert result["cr3"] == "0x372000"
    assert result["cpus"] == 4
    assert result["driver"]["name"] == "ati2mtag.sys"
    assert result["driver"]["base"] == MODULE_BASE
    assert result["driver"]["size"] == MODULE_SIZE
    assert result["loaded_sha256"] == "79a2ae00e3f7ca7297a8a55a34b10025b29dc70502a3b7c3e79952170b9e7a7e"
    cand = result["candidate"]
    assert cand["path"].endswith("work/rea/combined-ati2mtag.sys")
    assert cand["disk_sha256"] == "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
    assert cand["match_ratio"] > 0.99
    assert result["pages_present"] == 2150
    assert "0x808000" in result["pages_missing"]
    assert len(result["driver_threads"]) == 4
    tids = sorted(t["tid"] for t in result["driver_threads"])
    assert tids == [400, 404, 408, 412]
    t412 = next(t for t in result["driver_threads"] if t["tid"] == 412)
    assert t412["start"] == "0x%x" % (MODULE_BASE + 0x43CF0)
    assert t412["ethread"] == "0xfffffadfb5368be8"
    assert result["dump_sha256"] == DUMP_SHA
    # KTHREAD stack fields +0x10/+0x18/+0x20 and the containment relation
    assert int(t412["limit"], 16) <= int(t412["kernel_rsp"], 16) <= int(t412["initial"], 16)
    assert int(t412["initial"], 16) - int(t412["limit"], 16) == 0x5E00


def test_loaded_globals_device_extension_event_and_wait_frame_match_dump_bytes(result):
    assert result["globals_check"] == "match"
    assert result["globals_map_hash"] == result["globals_hash"]
    assert result["event_check"] == "match"
    assert result["event_hash"] == "809a4600e99b8aa1ac3afbb50b26197ec94856d55030b5483c8107b086c28ea2"
    assert result["event_map_hash"] == result["event_hash"]
    assert result["device_extension_object"]["device_object"] == "0xfffffadfb4d61070"
    assert result["device_extension_object"]["signature"] == "vPrt"
    assert result["device_extension_va"] == "0xfffffadfb4d611c0"
    assert result["device_extension_check"] == "match"
    mirror = result["device_extension_mirror"]
    assert mirror["sha256"] == result["device_extension_hash"]
    assert mirror["readback_sha256"] == mirror["sha256"]
    ev = result["smc_evidence"]
    assert ev["smc_after_sram_digest"].startswith("240f2dd7")
    assert ev["smc_after_sram_bytes"] == 131072
    assert ev["smc_after_all_zero"] is False
    assert ev["run_candidate_sha256"] == "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
    assert "assumption" in result["smc_assumption"]
    wf = result["wait_frame"]
    assert wf is not None
    assert int(wf["event"], 16) == MODULE_BASE + 0x5BC580
    assert int(wf["rsp"], 16) - int(wf["ksp"], 16) == 0x2A0
    assert int(wf["slot"], 16) + 8 == int(wf["rsp"], 16)
    # the dump's stack carries the recorded frame returns; the active wait call is +0x44dcf
    assert "+0x4c654" in result["tid412_stack_returns"]
    assert "+0x44dd5" in result["tid412_stack_returns"]


def test_resumed_wait_deadlocks_under_carried_silent_and_returns_when_answered(result):
    runs = {(r["state"], r["policy"]): r for r in result["smc_runs"]}
    assert len(runs) == 4 * 5
    for state in ("rom", "halted", "running-carried"):
        for policy in ("silent", "ok", "fail", "unknown", "busy"):
            r = runs[(state, policy)]
            assert r["wait_returned"] is False, (state, policy, r)
            assert r["status"] == "deadlock", (state, policy, r)
            assert r["smc_reply"] == 0
    for policy in ("silent", "ok", "fail", "unknown", "busy"):
        r = runs[("running", policy)]
        if policy == "silent":
            assert r["wait_returned"] is False and r["status"] == "deadlock"
        else:
            assert r["wait_returned"] is True and r["status"] == "complete", (policy, r)
        assert r["smc_reply"] == {"silent": 0, "ok": 1, "fail": 0xFF,
                                  "unknown": 0xFE, "busy": 1}[policy]


def test_report_names_context_and_wait_object_on_the_hung_state(result):
    text = result["deadlock_text"]
    assert "deadlock" in text and "Tid 412" in text
    assert "wait=0x5cc580" in text
    assert "module offset +0x44dd5" in text
    assert "ring consumer" in text
    assert "SMCModel" in result["ring_consumer_model"]
    assert "+0x36170 is not executed" in result["ring_consumer_model"]
    assert "100 ms polling timeout" in result["wait_context_note"]
    assert "assumption" in result["smc_assumption"]
    assert result["smc_evidence"]["run_pre_start_smc"]["smc_clock_on"] is False
    assert result["smc_evidence"]["run_pre_start_smc"]["smc_pc_c"] == "0x00000000"


def test_the_management_thread_is_named_by_its_start_and_not_by_its_id():
    """Thread ids differ from boot to boot; 412 was one dump's."""
    def row(tid, start):
        return {"thread": {"tid": tid, "start": MODULE_BASE + start}, "context": {}}
    driver = {"base": MODULE_BASE, "size": MODULE_SIZE}
    rows = [row(412, 0x1000), row(396, 0x43CF0)]
    assert ed.management_thread(rows, driver)["thread"]["tid"] == 396
    assert ed.management_thread(rows[:1], driver) is None
