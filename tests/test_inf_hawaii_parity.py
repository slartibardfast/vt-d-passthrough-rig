"""The INF holds both Hawaii DIDs (plan/0012#the-escape-redirect-and-inf-parity).

The task asks the INF to hold entries for `0x67B0` and `0x67B1`. The candidate bound only `0x67B0`;
this pins both, and that each model string the hardware section uses is actually defined in
[Strings] - an INF that references an undefined string installs nothing.
"""
import os
import re

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INF = os.path.join(RIG, "work", "candidates", "CA178340-hawaii.inf")
DIDS = (0x67B0, 0x67B1)


def text():
    if not os.path.exists(INF):
        pytest.skip("the candidate INF is not staged on this machine")
    return open(INF, errors="replace").read()


def test_both_hawaii_dids_bind_to_the_hawaii_section():
    t = text()
    for did in DIDS:
        pat = re.compile(r'^".*"\s*=\s*ati2mtag_Hawaii\s*,\s*PCI\\VEN_1002&DEV_'
                         + ("%04X" % did), re.M | re.I)
        assert pat.search(t), "DEV_%04X does not bind to ati2mtag_Hawaii" % did


def test_every_model_string_the_binding_uses_is_defined():
    t = text()
    strings = t.split("[Strings]", 1)[1]
    defined = set(re.findall(r"^([A-Za-z0-9_.]+)\s*=", strings, re.M))
    for did in DIDS:
        m = re.search(r'^"%([^%]+)%"\s*=\s*ati2mtag_Hawaii\s*,\s*PCI\\VEN_1002&DEV_'
                      + ("%04X" % did), t, re.M | re.I)
        assert m, "no binding line for DEV_%04X" % did
        assert m.group(1) in defined, "%s is used but not defined in [Strings]" % m.group(1)
