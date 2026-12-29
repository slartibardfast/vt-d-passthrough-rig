"""The SRAM read and the ucode compare as words (call/0066), not as bytes."""
import os
import struct

import pytest

import smc_image_match as sim

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
N = sim.LOAD_BYTES // 4
IMAGE = struct.pack(">%dI" % N, *((i * 0x01010101 + 0x10203) & 0xFFFFFFFF for i in range(N)))


def read(image=IMAGE, change=()):
    w = list(struct.unpack(">%dI" % N, image))
    for off in change:
        w[off // 4] ^= 0x5A
    return struct.pack("<%dI" % N, *w)


def test_a_loaded_image_matches_exactly():
    r = sim.match(read(), IMAGE)
    assert r["match"] and r["exact"] and r["equal"] == N


def test_the_same_bytes_in_file_order_do_not_match():
    """The comparison call/0053 made: the raw read against the file, byte for byte."""
    assert not sim.match(IMAGE, IMAGE)["match"]


def test_tables_written_after_the_start_do_not_unmake_the_match():
    r = sim.match(read(change=range(sim.CODE_END, sim.CODE_END + 0x800, 4)), IMAGE)
    assert r["match"] and not r["exact"] and r["first_difference"] == hex(sim.CODE_END)


def test_one_changed_code_word_is_not_a_match():
    r = sim.match(read(change=[sim.CODE_END - 4]), IMAGE)
    assert not r["match"] and r["code_words_different"] == 1


def test_a_short_read_is_not_a_match():
    assert not sim.match(read()[:-4], IMAGE)["match"]


@pytest.mark.parametrize("run,name,want", [
    ("q1-witness-1-20261214T180906Z", "smc-load-time.bin", "exact"),
    ("q1-witness-2-20261214T182850Z", "smc-load-time.bin", "exact"),
    ("q1-witness-3-20261214T190339Z", "smc-load-time.bin", "exact"),
    ("q1-smc-load-5-20261214T162650Z", "smc-after.bin", "match"),
    ("q1-smc-load-1-20261214T152354Z", "smc-after.bin", "no"),
])
def test_the_recorded_reads(run, name, want):
    """The December reads: exact at load time, matching after the run, absent on a wrong fill."""
    path = os.path.join(RIG, "work", "runs", run, name)
    if not (os.path.exists(path) and os.path.exists(sim.DEFAULT_UCODE)):
        pytest.skip("the recorded read is not on this machine")
    r = sim.match(open(path, "rb").read(), sim.payload_of(sim.DEFAULT_UCODE))
    assert r["match"] is (want != "no")
    assert r.get("exact") is (want == "exact")
