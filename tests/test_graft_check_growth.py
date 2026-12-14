"""graft-check must be able to validate `add-section`.

The builder can append a section, but the checker refused every run that changed the image size,
so no added-section delta could carry a pre-declared expectation - the one thing the graft discipline
exists to require. An expectation that declares `output_size` makes the growth checkable; a growth
without the declaration is still refused, and a declared size that does not match is refused too.
"""
import json
import os
import struct
import subprocess
import sys

import pytest


def exact_ranges(base_path, out_path):
    sys.path.insert(0, RIG)
    import graft
    a = open(base_path, "rb").read()
    b = open(out_path, "rb").read()
    _pe, _n, opt, *_rest = graft._pe_layout(b)
    checksum = set(range(opt + 64, opt + 68))
    n = min(len(a), len(b))
    ranges = []
    i = 0
    while i < n:
        if a[i] != b[i] and i not in checksum:
            j = i
            while j < n and a[j] != b[j]:
                j += 1
            ranges.append([hex(i), hex(j)])
            i = j
        else:
            i += 1
    return ranges

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CHECK = os.path.join(RIG, "graft-check.py")
BASE = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")


def run(*args):
    return subprocess.run([sys.executable, CHECK, *args], capture_output=True, text=True)


@pytest.fixture
def grown(tmp_path):
    if not os.path.exists(BASE):
        pytest.skip("the base image is not ingested on this machine")
    blob = b"\x90" * 16
    donor = tmp_path / "donor.bin"
    donor.write_bytes(blob)
    man = {"delta_id": "growth-test", "ops": [
        {"op": "add-section", "name": ".grow", "donor": "donor.bin", "donor_at": 0, "size": 16},
        {"op": "pe-checksum"}]}
    (tmp_path / "m.json").write_text(json.dumps(man))
    out = subprocess.run([sys.executable, os.path.join(RIG, "graft.py"), BASE,
                          str(tmp_path / "m.json"), str(tmp_path / "out.sys")],
                         capture_output=True, text=True)
    if out.returncode != 0:
        pytest.skip("the base tool could not apply the manifest: %s" % out.stderr.strip())
    return tmp_path


def test_a_declared_growth_validates(grown):
    out = grown / "out.sys"
    import hashlib
    exp = {"delta_id": "growth-test", "base_size": os.path.getsize(BASE),
           "base_sha256": hashlib.sha256(open(BASE, "rb").read()).hexdigest(),
           "output_size": os.path.getsize(out),
           "output_sha256": hashlib.sha256(open(out, "rb").read()).hexdigest(),
           "deployable": True, "changed_ranges": exact_ranges(BASE, str(out)),
           "donors": {"donor.bin": {"size": 16,
                                    "sha256": hashlib.sha256(b"\x90" * 16).hexdigest()}}}
    (grown / "e.json").write_text(json.dumps(exp))
    r = run("--base", BASE, "--manifest", str(grown / "m.json"), "--expect", str(grown / "e.json"))
    assert r.returncode == 0, r.stdout + r.stderr


def test_an_undeclared_growth_is_refused(grown):
    out = grown / "out.sys"
    import hashlib
    exp = {"delta_id": "growth-test", "base_size": os.path.getsize(BASE),
           "base_sha256": hashlib.sha256(open(BASE, "rb").read()).hexdigest(),
           "output_sha256": hashlib.sha256(open(out, "rb").read()).hexdigest(),
           "deployable": True, "diff_mode": "within", "changed_ranges": [["0x0", "0x1"]],
           "donors": {"donor.bin": {"size": 16,
                                    "sha256": hashlib.sha256(b"\x90" * 16).hexdigest()}}}
    (grown / "e.json").write_text(json.dumps(exp))
    r = run("--base", BASE, "--manifest", str(grown / "m.json"), "--expect", str(grown / "e.json"))
    assert r.returncode != 0
