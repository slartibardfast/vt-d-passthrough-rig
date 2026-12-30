"""PowerPlay evidence classification and fail-closed behavior."""

import hashlib
import json
from pathlib import Path

import pp_verdict


CANDIDATE = "a" * 64


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(tmp_path: Path, kdc="PowerPlay initialization completed\n", captor=""):
    run = tmp_path / "run"
    run.mkdir()
    (run / "kdc-live.log").write_text(kdc)
    (run / "captor-catches.log").write_text(captor)
    metadata = {
        "candidate_sha256": CANDIDATE,
        "boot_id": "test-boot",
        "session_ready": True,
        "abandoned": False,
        "desktop_reached": True,
        "manual_resume": False,
        "expected_captor": [],
        "artifacts": {
            "kdc-live.log": sha(run / "kdc-live.log"),
            "captor-catches.log": sha(run / "captor-catches.log"),
        },
    }
    (run / "run.json").write_text(json.dumps(metadata))
    markers = tmp_path / "markers.json"
    markers.write_text(json.dumps({
        "init_completed": ["PowerPlay initialization completed"],
        "assert_patterns": ["(?i)(?:PowerPlay|\\bPP\\b).*assert|assert.*(?:PowerPlay|\\bPP\\b)"],
        "failure_patterns": ["(?i)Invalid ASIC family"],
    }))
    return run, markers


def status(run, markers):
    return pp_verdict.evaluate(run, markers)["status"]


def test_clean_requires_positive_marker(tmp_path):
    run, markers = fixture(tmp_path)
    assert status(run, markers) == pp_verdict.CLEAN
    markers.write_text(json.dumps({"init_completed": []}))
    assert status(run, markers) == pp_verdict.INCONCLUSIVE


def test_missing_or_stale_log_is_inconclusive(tmp_path):
    run, markers = fixture(tmp_path)
    (run / "kdc-live.log").write_text("stale")
    assert status(run, markers) == pp_verdict.INCONCLUSIVE


def test_unexpected_assert_fails_even_with_later_success(tmp_path):
    run, markers = fixture(
        tmp_path,
        "junk PowerPlay assert at site-A\nPowerPlay initialization completed\n")
    assert status(run, markers) == pp_verdict.ASSERT_FAIL


def test_known_failure_output_fails(tmp_path):
    run, markers = fixture(tmp_path, "Invalid ASIC family\n")
    assert status(run, markers) == pp_verdict.ASSERT_FAIL


def test_unknown_captor_output_is_inconclusive(tmp_path):
    run, markers = fixture(tmp_path, captor="unknown catch\n")
    assert status(run, markers) == pp_verdict.INCONCLUSIVE


def declare_expected(run, markers, include_dump=True):
    fingerprint = "ati2mtag+0x1234"
    kdc = f"PowerPlay assert {fingerprint}\nPowerPlay initialization completed\n"
    captor = f"caught {fingerprint}\n"
    (run / "kdc-live.log").write_text(kdc)
    (run / "captor-catches.log").write_text(captor)
    (run / "context.txt").write_text("context")
    if include_dump:
        (run / "catch.bin").write_bytes(b"dump")
    metadata = json.loads((run / "run.json").read_text())
    metadata["expected_assert"] = fingerprint
    metadata["manual_resume"] = True
    metadata["artifacts"] = {
        "kdc-live.log": sha(run / "kdc-live.log"),
        "captor-catches.log": sha(run / "captor-catches.log"),
        "context.txt": sha(run / "context.txt"),
    }
    if include_dump:
        metadata["artifacts"]["catch.bin"] = sha(run / "catch.bin")
    (run / "run.json").write_text(json.dumps(metadata))
    event = {
        "fingerprint": fingerprint,
        "first_chance": True,
        "second_chance": False,
        "resumed": True,
        "context": "context.txt",
        "dump": "catch.bin",
    }
    (run / "pp-events.json").write_text(json.dumps([event]))


def test_predeclared_experimental_catch_is_not_clean(tmp_path):
    run, markers = fixture(tmp_path)
    declare_expected(run, markers)
    assert status(run, markers) == pp_verdict.EXPECTED


def test_experimental_catch_without_dump_is_inconclusive(tmp_path):
    run, markers = fixture(tmp_path)
    declare_expected(run, markers, include_dump=False)
    assert status(run, markers) == pp_verdict.INCONCLUSIVE


def test_expected_catch_that_does_not_occur_is_inconclusive(tmp_path):
    run, markers = fixture(tmp_path)
    metadata = json.loads((run / "run.json").read_text())
    metadata["expected_assert"] = "ati2mtag+0x1234"
    (run / "run.json").write_text(json.dumps(metadata))
    assert status(run, markers) == pp_verdict.INCONCLUSIVE


def test_wrapper_returns_zero_for_expected_only_when_allowed(tmp_path):
    run, markers = fixture(tmp_path)
    declare_expected(run, markers)
    argv = ["--run", str(run), "--markers", str(markers)]
    assert pp_verdict.main(argv) == 10
    assert pp_verdict.main(argv + ["--allow-expected"]) == 0
    assert json.loads((run / "pp-verdict.json").read_text())["status"] == pp_verdict.EXPECTED


# The completion marker (call/0069): the DPM table in the SMC's memory and a sampled clock above level 0.
# The table bytes come from test_dpm_table's builder; made-up bytes prove the rule, not the hardware.

def with_dpm(tmp_path, table=True, profiles=("0x0", "0x10100"), bind=True, kdc="quiet\n"):
    import dpm_table
    import struct
    run, markers = fixture(tmp_path, kdc=kdc)
    markers.write_text(json.dumps({"init_completed": [], "dpm_state": True,
                                   "assert_patterns": json.loads(REAL_MARKERS.read_text())["assert_patterns"],
                                   "failure_patterns": []}))
    words = [0] * 0x2000
    where = 0x20100

    def put(addr, value):
        words[(addr - dpm_table.BASE) // 4] = value
    if table:
        put(dpm_table.TABLE_PTR, where)
        put(where + dpm_table.COUNTS, int.from_bytes(bytes([8, 2, 1, 0]), "big"))
        for i, clock in enumerate(dpm_table.SCLK):
            at = where + dpm_table.GRAPHICS + i * dpm_table.GRAPHICS_SIZE
            put(at + 4, 1000 * dpm_table.VOLTAGE_SCALE)
            put(at + 0xC, clock)
        for i, clock in enumerate(dpm_table.MCLK):
            at = where + dpm_table.MEMORY + i * dpm_table.MEMORY_SIZE
            put(at, 1000 * dpm_table.VOLTAGE_SCALE)
            put(at + 0x10, clock)
    (run / "smc-after.bin").write_bytes(struct.pack("<%dI" % len(words), *words))
    (run / "clock-samples.jsonl").write_text(
        '{"t": 0, "msg": "0x14a"}\n' + "".join('{"t": 1, "profile": "%s"}\n' % p for p in profiles))
    if bind:
        pp_verdict.bind_completion(run)
    return run, markers


REAL_MARKERS = Path(__file__).resolve().parent.parent / "fixtures" / "graft" / "pp-markers.json"


def test_both_halves_make_a_clean_boot(tmp_path):
    run, markers = with_dpm(tmp_path)
    verdict = pp_verdict.evaluate(run, markers)
    assert verdict["status"] == pp_verdict.CLEAN, verdict


def test_each_missing_half_is_named(tmp_path):
    for name, kw, why in (("a", {"table": False}, "DPM table"), ("b", {"profiles": ("0x0",) * 60}, "level 0"),
                          ("c", {"profiles": ()}, "no clock sample"), ("d", {"bind": False}, "pp-completion")):
        (tmp_path / name).mkdir()
        verdict = pp_verdict.evaluate(*with_dpm(tmp_path / name, **kw))
        assert verdict["status"] == pp_verdict.INCONCLUSIVE, name
        assert any(why in r for r in verdict["reasons"]), (name, verdict)


def test_a_changed_file_is_not_a_witness(tmp_path):
    run, markers = with_dpm(tmp_path)
    (run / "clock-samples.jsonl").write_text('{"t": 1, "profile": "0x70100"}\n')
    assert status(run, markers) == pp_verdict.INCONCLUSIVE


def test_completion_does_not_excuse_an_error_or_a_warning(tmp_path):
    for name, line in (("e", "Error[PP_PowerPlay]: cislands_hwmgr.c[6696]  -- Assertion 'x' has failed: y"),
                       ("w", "oWarning[PP_PowerPlay]: peci.c[1107]  -- 'x' is false: timed out!")):
        (tmp_path / name).mkdir()
        run, markers = with_dpm(tmp_path / name, kdc=line + "\n")
        assert status(run, markers) == pp_verdict.ASSERT_FAIL, name


def test_the_shipped_markers_use_the_dpm_state():
    markers = json.loads(REAL_MARKERS.read_text())
    assert markers["dpm_state"] is True and markers["init_completed"] == []
