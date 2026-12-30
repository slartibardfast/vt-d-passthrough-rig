"""Map pins exported to tests (plan/0013#map-pins-exported-to-tests).

map-pins.py turns a map row (image sha256, address, expected bytes, name) into a pin file under
fixtures/map-pins/, and the generic check here loads every pin file and checks the bytes at each
address in the image named by sha256 (skipping with a named reason if the image is absent). The
three maps (xpdm-map, register-census, smc-message-map) have their pins under fixtures/map-pins/,
so a map and its tests cannot drift: regenerating a map and its pins makes a moved site fail.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "map-pins.py"
PINS = RIG / "fixtures" / "map-pins"
IMAGE = RIG / "work" / "rea" / "combined-ati2mtag.sys"
SHA = "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
IMAGES = {SHA: "work/rea/combined-ati2mtag.sys",
          "28bcfde38c9daf4f2e4d1f7204771cc53c356010057449df2ee22b0c2b5cf4de":
          "work/candidates/hawaii-mc.sys",
          "03842043233e7c6db8f494d453ea5d1a15bff932e73c03be5d880091604f076a":
          "work/candidates/evv-reader.sys",
          "477d05c91376d8e5efaa1c49972ad20c9c913d5936b7fdd68619676e8ad95bd8":
          "work/candidates/hawaii-powertune.sys",
          "db81be4ffbf874398b5bfcfbadb1651cb9dfef27efc84a339d36f14e911cc079":
          "work/candidates/hawaii-superset.sys",
          "80ff2efd1676ff3a33023fe3e0a721d67a6e4529ff32a37ce83d61f95fdb43da":
          "work/candidates/hawaii-link.sys",
          "52cf1106f32e1582c65d271a10d43769265fd631e5d29d50b4f7e69ce1eca428":
          "work/candidates/hawaii-tiling.sys",
          "0ee89f3b5c8f9f29ef53da2f2578a5e82135927b1d07bb7d23738bd1017b92f2":
          "work/candidates/hawaii-lanes.sys",
          "ea5b5f753e68b997357e746750b63cd5f635bf80fb9235fad087c2546c127bae":
          "work/candidates/hawaii-fan.sys"}

spec = __import__("importlib.util").util.spec_from_file_location("map_pins", TOOL)
mp = __import__("importlib.util").util.module_from_spec(spec)
spec.loader.exec_module(mp)


def test_the_three_maps_have_pin_files_naming_the_image():
    files = {p.name: p for p in PINS.glob("*.tsv")}
    for sha in IMAGES:
        for kind in ("xpdm", "regs", "smc-messages"):
            name = "%s-%s.tsv" % (kind, sha[:8])
            assert name in files, "no pin file for %s: %s" % (kind, sorted(files))
    loaded = mp.load_pins(str(PINS))
    for path, _kind, sha, hint, pins in loaded:
        assert hint == IMAGES.get(sha), (path, sha, hint)
        assert pins, path
    for image in IMAGES:
        sizes = {kind: len(pins) for _p, kind, sha, _h, pins in loaded if sha == image}
        assert sizes["xpdm"] > 1900
        assert sizes["regs"] > 15000
        # hawaii-fan sends both fan starts from one helper
        assert sizes["smc-messages"] == (206 if IMAGES[image].endswith("hawaii-fan.sys") else 207)


def test_every_pin_matches_the_image_bytes():
    checked, skipped, problems = mp.verify_pins(str(PINS), str(RIG))
    if skipped:
        pytest.skip("; ".join(w for _p, _s, w in skipped))
    assert not problems, problems[:5]
    assert checked == sum(len(e[4]) for e in mp.load_pins(str(PINS)))


def test_map_pins_check_cli_is_clean():
    if not IMAGE.is_file():
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 %s) is absent" % SHA[:8])
    r = subprocess.run([sys.executable, str(TOOL), "check", "--pins-dir", str(PINS)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 problems" in r.stdout


def test_a_pin_whose_bytes_differ_fails_with_the_site_named(tmp_path):
    if not IMAGE.is_file():
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 %s) is absent" % SHA[:8])
    src = PINS / ("smc-messages-%s.tsv" % SHA[:8])
    dst_dir = tmp_path / "pins"
    dst_dir.mkdir()
    dst = dst_dir / src.name
    lines = src.read_text().splitlines()
    header, rows = lines[:2], lines[2:]
    assert rows
    # corrupt one pinned site's expected bytes
    p = rows[5].split("\t")
    bad = bytearray.fromhex(p[3])
    bad[0] ^= 0xFF
    p[3] = bad.hex()
    rows[5] = "\t".join(p)
    dst.write_text("\n".join(header + rows) + "\n")

    r = subprocess.run([sys.executable, str(TOOL), "check", "--pins-dir", str(dst_dir)],
                       capture_output=True, text=True)
    assert r.returncode == 1, r.stdout
    addr = "0x%x" % int(p[1], 16)
    assert addr in r.stdout, r.stdout
    assert p[2] in r.stdout, r.stdout
    assert "bytes differ" in r.stdout
    checked, _skipped, problems = mp.verify_pins(str(dst_dir), str(RIG))
    assert len(problems) == 1
    assert problems[0][1] == int(p[1], 16) and problems[0][2] == p[2]
