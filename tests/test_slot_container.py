"""The slot container's pins (plan/0012#the-donor-repacked-in-the-slot-container-format).

Both drivers package the SMC image in one container shape; these tests parse
each side, round-trip the base slot's container byte for byte, and pin the
donor payload's recorded diff against hawaii_smc.bin's ucode. Skipped, never
faked, when an image is not ingested; the hashes bind the pins to the recorded
files.
"""
import hashlib
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import slot_container

BASE = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "rea", "stageE-ati2mtag.sys"))
BASE_SHA256 = "8a77818c"          # the recorded prefix; the assert binds the file to it
COMBINED = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "candidates", "combined-ati2mtag.sys"))
COMBINED_SHA256 = "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
WIN7 = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "work", "rea", "win7-x64-atikmdag.sys"))
WIN7_SHA256 = "119c85492edca82731e23a261de39a72783713b01b89d8fa2f47400eb03c7c57"
HAWAII = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "fixtures", "graft", "hawaii_smc.bin"))
HAWAII_SHA256 = "a281f69e608fe0492458164380729655d86abd34280fe9d1cd35f07f7fb57236"

BASE_OFF = 0x339D10      # VA 0x34BF10; the source VA 0x32C120 is packed 0x319F20
BASE_EXTENT = 0x160      # head, padding, and the 36 script pairs, as measured
DONOR_VA = 0xD7F280      # the Win7 container's own VA (its payload is at +0x40)


def sections(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    opt = pe + 24
    n = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    ib = struct.unpack_from("<Q", data, opt + 24)[0]
    out = []
    for i in range(n):
        o = opt + optsz + i * 40
        name = data[o:o + 8].rstrip(b"\0").decode()
        vsz, va, rsz, ro = struct.unpack_from("<IIII", data, o + 8)
        out.append((name, ib + va, vsz, ro, rsz))
    return out


def off_of(secs, va):
    for name, v, vsz, ro, rsz in secs:
        if v <= va < v + rsz:
            return ro + (va - v)
    pytest.fail("va %#x not in a section" % va)


def _load(path, sha_prefix):
    if not os.path.exists(path):
        pytest.skip("%s not ingested (work); the pins never fake it" % os.path.basename(path))
    data = open(path, "rb").read()
    assert hashlib.sha256(data).hexdigest().startswith(sha_prefix)
    return data


@pytest.fixture(scope="module")
def base():
    return _load(BASE, "8a77818c")


@pytest.fixture(scope="module")
def combined():
    return _load(COMBINED, "f6f2e686")


@pytest.fixture(scope="module")
def win7():
    return _load(WIN7, "119c8549")


@pytest.fixture(scope="module")
def hawaii():
    return _load(HAWAII, "a281f69e")


def test_base_slot_container_parses(base):
    c = slot_container.parse(base, BASE_OFF, BASE_EXTENT)
    assert c["count"] == 1
    assert c["reserved"] == 0
    assert c["load"] == 0x20000
    assert c["size"] == 0x1FDEC
    assert c["source"] == 0x32C120
    assert len(c["script"]) == 36
    assert c["script"][0] == (0x70, 0x04400000)
    assert c["script"][-1] == (0x9F, 0x0B47E00)


def test_base_slot_container_round_trips(base, combined):
    for image in (base, combined):
        c = slot_container.parse(image, BASE_OFF, BASE_EXTENT)
        assert slot_container.serialize(c) == image[BASE_OFF:BASE_OFF + BASE_EXTENT]


def test_donor_win7_container_parses(win7):
    secs = sections(win7)
    o = off_of(secs, DONOR_VA)
    c = slot_container.parse(win7, o, 0x40)
    assert c["count"] == 1
    assert c["load"] == 0x20000
    assert c["size"] == 0x139A0
    assert c["source"] == DONOR_VA + 0x40
    assert c["script"] == []


def test_donor_payload_head_is_pinned(win7):
    secs = sections(win7)
    src = off_of(secs, DONOR_VA + 0x40)
    assert win7[src:src + 24].hex(" ") == (
        "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 10 08 00")


def test_repacked_donor_payload_carries_the_recorded_diff(win7, hawaii):
    secs = sections(win7)
    src = off_of(secs, DONOR_VA + 0x40)
    donor_payload = win7[src:src + 0x139A0]
    ucode = hawaii[0x100:]
    r = slot_container.repack(donor_payload)
    assert slot_container.parse(r, 0, slot_container.HEAD).get("size") == len(donor_payload)
    assert r[slot_container.HEAD:] == donor_payload
    # the recorded diff: the donor's own ucode is not hawaii_smc.bin's
    assert len(donor_payload) == 0x139A0
    assert len(ucode) == 0x1FDEC
    assert hashlib.sha256(donor_payload).hexdigest() == (
        "fccf30d3b213f552f4725d0a8ab17e74848bebd022a58ea870632258e093526a")
    assert hashlib.sha256(ucode).hexdigest() == (
        "9eac7983d0a96d60a887b1da00874968e85191bdddea8d2da5dbae6e44990503")
    first = next(i for i in range(min(len(donor_payload), len(ucode)))
                 if donor_payload[i] != ucode[i])
    assert first == 0x15


@pytest.mark.parametrize("va, size, version, chip", [
    (0xD7F280, 0x139A0, 0x100800, "iceland"),
    (0xD92C60, 0x1FDEC, 0x0B1900, "bonaire"),
    (0xDB2A90, 0x1FDEC, 0x0F0F00, "hawaii"),
])
def test_win7_carries_one_container_per_chip(win7, va, size, version, chip):
    """Correction (2026-12-29): the container first repacked as "the donor" is Iceland's.
    Win7's Hawaii image is the third one."""
    o = off_of(sections(win7), va)
    c = slot_container.parse(win7, o, 0x40)
    assert (c["load"], c["size"], c["source"]) == (0x20000, size, va + 0x40)
    payload = win7[o + 0x40:o + 0x40 + size]
    assert slot_container.version_of(payload) == version
    assert slot_container.chip_of(payload) == chip


def test_the_linux_and_stock_images_name_their_chips(base, hawaii):
    assert slot_container.chip_of(hawaii[0x100:]) == "hawaii"
    assert slot_container.version_of(base[0x319F20:0x319F20 + 0x1FDEC]) == 0x0B1003
    assert slot_container.chip_of(bytes(0x40)) is None
