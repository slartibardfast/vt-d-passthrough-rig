"""Is the desktop's picture readable (plan/0012#the-display-verdict-on-the-superset)?

Boots 102 to 111 (2026-12-30) were drawn by the AMD driver and held wallpaper blocks in the wrong places,
mixed with noise. The grade asked who drew the desktop and never looked at it.
"""
import random
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import desktop_picture as dp

RUNS = Path(__file__).resolve().parent.parent / "work" / "runs"


def bmp(path, pixel, w=640, h=480):
    raw = b"".join(bytes(pixel(x, y)) for y in reversed(range(h)) for x in range(w))
    path.write_bytes(b"BM" + struct.pack("<IHHI", 54 + len(raw), 0, 0, 54)
                     + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(raw), 0, 0, 0, 0) + raw)
    return path


def scene(x, y):
    if y >= 400:
        return 180, 90, 30
    if 100 <= y < 140 and 50 <= x < 300:
        return 255, 255, 255
    return 200 - y // 4, 120 + x // 11, 60 + y // 5


def test_a_smooth_desktop_passes(tmp_path):
    assert dp.main(["", str(bmp(tmp_path / "a.bmp", scene))]) == 0


def test_blocks_of_noise_fail(tmp_path):
    r = random.Random(1)
    bad = {(r.randrange(80), r.randrange(60)) for _ in range(900)}
    noise = lambda x, y: [r.randrange(256) for _ in range(3)] if (x // 8, y // 8) in bad else scene(x, y)
    assert dp.main(["", str(bmp(tmp_path / "a.bmp", noise))]) == 1


def test_right_blocks_in_wrong_places_fail_without_any_noise(tmp_path):
    order = list(range(4800))
    random.Random(2).shuffle(order)

    def moved(x, y):
        k = order[y // 8 * 80 + x // 8]
        return scene(k % 80 * 8 + x % 8, k // 80 * 8 + y % 8)
    assert dp.main(["", str(bmp(tmp_path / "a.bmp", moved))]) == 1


def test_a_blank_screen_is_not_a_desktop(tmp_path):
    assert dp.main(["", str(bmp(tmp_path / "a.bmp", lambda x, y: (0, 0, 0)))]) == 1


def test_a_missing_picture_is_an_input_error(tmp_path):
    assert dp.main(["", str(tmp_path / "none.bmp")]) == 2


@pytest.mark.parametrize("arm", ["hawaii-superset", "hawaii-link"])
def test_the_recorded_amd_desktops_are_scrambled(arm):
    found = [p for p in RUNS.glob("attr-r1[01][0-9]-%s-*/evidence/WINDOWS/desktop.bmp" % arm)
             if dp.read(p)[0] == 2560]
    if not found:
        pytest.skip("no display boot of %s is recorded on this machine" % arm)
    for p in found:
        assert not dp.judge(dp.read(p))["readable"], p
