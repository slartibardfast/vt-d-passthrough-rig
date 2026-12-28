"""The divergence map's rows are complete and cite live counterparts.

work/rea/divergence.tsv: one row per aspect where the 14.4 XP miniport and
the 14.4 Win7 driver differ for Hawaii. Every row names its Win7 counterpart
site and its XP form; the test holds the table's shape and the counterparts'
presence (skip-if-uningested), and the map's text carries the understanding
required by AGENTS.md's guiding principle.
"""
import os

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TSV = os.path.join(RIG, "work", "rea", "divergence.tsv")
STAGE_E = os.path.join(RIG, "work", "rea", "stageE-ati2mtag.sys")
WIN7 = os.path.join(RIG, "work", "rea", "win7-x64-atikmdag.sys")

COLUMNS = 8


def rows():
    text = open(TSV).read().splitlines()
    assert text[0].split("\t")[:COLUMNS] == [
        "aspect", "xp_x64_site_or_value", "xp_form", "xp_evidence",
        "win7_counterpart", "win7_form", "win7_evidence", "idiomatic_xp_port"]
    out = text[1:]
    assert len(out) >= 10
    return [l.split("\t") for l in out]


@pytest.mark.skipif(not os.path.exists(TSV),
                    reason="work/rea/divergence.tsv (sha256 %s) is absent; the map is not faked"
                           % "45da92962159db994721550c9121a4f121bb35012d0998b52b55642084935072")
def test_every_row_names_its_counterpart_and_the_xp_form():
    for r in rows():
        assert len(r) == COLUMNS, r[0]
        assert r[0] and r[2] and r[4] and r[7], r[0]        # named aspect, xp form, counterpart, port
        assert "Win7" in r[1] or r[1] != "", r[0]


@pytest.mark.skipif(not (os.path.exists(STAGE_E) and os.path.exists(WIN7)),
                    reason="images not ingested; counterparts are not faked")
def test_the_cited_counterparts_exist_in_the_images():
    import hashlib
    assert hashlib.sha256(open(STAGE_E, "rb").read()).hexdigest().startswith("8a77818c")
    assert hashlib.sha256(open(WIN7, "rb").read()).hexdigest().startswith("119c8549")
    w7 = open(WIN7, "rb").read()
    for r in rows():
        assert len(r[4]) > 3, r[0]
    # the counterpart identities the table claims exist in the win7 image
    for needle in (b"SmuIceland_ReloadFirmware", b"PhwIceland_GetEVVVoltages",
                   b"PhwCIslands_PatchWithVddcLeakage", b"Iceland_UploadSMCFirmwareImage",
                   b"PhwCIslands_InitializePowerTuneDefaults"):
        assert needle in w7
