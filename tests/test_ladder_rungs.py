"""The cumulative ladder's rungs are re-derivable (plan/0012#the-item-ladder-channels).

The rungs are built by `compose_superset.py`: rung 1 the SMC load, rung 2 + the Hawaii powertune
select, rung 3 + the leakage/EVV fill, rung 4 + the vddci compares (the superset). Each carries a
pre-declared expectation, and this test re-derives every rung and refuses a drift between the bytes
and the committed expectation. The channels and boots the task also names are not exercised here.
"""
import hashlib
import json
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import compose_superset
import graft

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SECTIONS = {1: None, 2: ".ptstub", 3: ".lkstub", 4: ".lkstub"}

# The rungs are built from the real stage-E candidate (sha256 8a77818ca9aeea19e6d5e
# cebcde789211fcc6d54ee4966e265092bce7bd69a5); real driver images are not committed.
BASE_SHA256 = "8a77818ca9aeea19e6d5ece6bcde789211fcc6d54ee4966e265092bce7bd69a5"
pytestmark = pytest.mark.skipif(
    not os.path.exists(compose_superset.BASE),
    reason="the real candidate work/rea/stageE-ati2mtag.sys (sha256 %s) is absent; "
           "real driver images are not committed" % BASE_SHA256)


def section_names(image):
    _pe, nsec, opt, _so, _fa, _sa, _h, _si, _sections = graft._pe_layout(image)
    import struct as st
    names = []
    o = opt + st.unpack_from("<H", image, _pe + 20)[0]
    for i in range(nsec):
        names.append(image[o + 40 * i:o + 40 * i + 8].rstrip(b"\0").decode())
    return names


@pytest.mark.parametrize("through", [1, 2, 3, 4])
def test_each_rung_rederives_to_its_committed_expectation(through):
    manifest, exp, out = compose_superset.build(through)
    suffix = "superset" if through == 4 else "ladder-r%d" % through
    committed = json.load(open(os.path.join(RIG, "fixtures", "graft",
                                            "manifest-%s.expect.json" % suffix)))
    assert hashlib.sha256(out).hexdigest() == committed["output_sha256"]
    assert len(out) == committed["output_size"]
    assert hashlib.sha256(manifest["ops"].__repr__().encode()).hexdigest()  # ops are non-empty
    assert manifest["ops"][-1]["op"] == "pe-checksum"


def test_the_sections_appear_at_the_rungs_that_add_them():
    names1 = section_names(compose_superset.build(1)[2])
    names2 = section_names(compose_superset.build(2)[2])
    names3 = section_names(compose_superset.build(3)[2])
    assert ".ptstub" not in names1 and ".lkstub" not in names1
    assert ".ptstub" in names2 and ".lkstub" not in names2
    assert ".ptstub" in names3 and ".lkstub" in names3
