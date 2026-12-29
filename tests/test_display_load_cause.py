"""Why `ati2dvag.dll` opens and never maps (plan/0012#the-display-mapping-failure-explained).

win32k asks for the display driver by the name in `InstalledDisplayDrivers`, resolved in
`\\SystemRoot\\System32`. The golden does not carry the file, so the load fails before
`DrvEnableDriver`: no DDI entry point and no video IOCTL runs. The two witnesses are independent.
The KD log shows the request and any module load, and the guest's own `dir` of System32 shows
whether the file is there.

The recorded runs live outside the repository; on a machine without them this skips.
"""
import re
from pathlib import Path

import pytest

RUNS = Path(__file__).resolve().parent.parent / "work" / "runs"
ASKED = re.compile(r"FILE_IO [^\n]*\\ati2dvag\.dll", re.I)
MAPPED = re.compile(r"MODULE LOAD[^\n]*ati2dvag", re.I)


def classify(kd_log, listing):
    return (bool(re.search(r"ati2dvag\.dll", listing, re.I)), bool(ASKED.search(kd_log)),
            bool(MAPPED.search(kd_log)))


def test_the_classifier_tells_a_request_from_a_load():
    ask = "[1] FILE_IO api=0x3430 \\SystemRoot\\System32\\ati2dvag.dll\n"
    load = "[1] MODULE LOAD pid=0 base=0x1 name=\\WINDOWS\\System32\\ati2dvag.dll\n"
    assert classify(ask, "atiicdxx.dat") == (False, True, False)
    assert classify(ask + load, "ati2dvag.dll") == (True, True, True)


def test_the_driver_maps_exactly_when_the_file_is_there():
    seen = {True: 0, False: 0}
    for run in sorted(RUNS.glob("*")):
        log, listing = run / "kdc-live.log", run / "evidence" / "WINDOWS" / "ati-files.txt"
        if not (log.is_file() and listing.is_file()):
            continue
        there, asked, mapped = classify(log.read_text(errors="replace"),
                                        listing.read_text(errors="replace"))
        if not asked:
            continue            # win32k never got as far as the request; it says nothing here
        assert mapped is there, run.name
        seen[there] += 1
    if not all(seen.values()):
        pytest.skip("the recorded runs are not on this machine")
