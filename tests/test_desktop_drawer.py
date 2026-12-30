"""Who draws the desktop, read from a dump: the module list and the mode's device record together.

`FakeDump` is a made-up memory with the few structures the reader follows; it proves the rules and is no
evidence about hardware. The real-dump cases run where the dumps are still held and skip elsewhere.
"""
import importlib.util
import json
import struct
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("desktop_drawer", RIG / "desktop-drawer.py")
dd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dd)

HEAD, ENTRIES, NAMES = dd.KERNEL + 0x3000, 0xFFFFFADF00000000, 0xFFFFFADF00010000
ATI, VGA = 0xFFFFF97FFF483000, 0xFFFFF97FFF600000


class FakeDump:
    def __init__(self, modules, record=None, pointers=(), closed=True):
        self.virt, self.phys = {}, bytearray(0x4000)
        self.loads = [(0, len(self.phys), 0)]
        block = bytearray(0x50)
        block[0x10:0x14] = b"KDBG"
        struct.pack_into("<Q", block, 0x18, dd.KERNEL)
        struct.pack_into("<Q", block, 0x48, HEAD)
        self.put(dd.KERNEL, bytes(0x1000))
        self.put(dd.KERNEL + 0x1000, bytes(0x100) + bytes(block) + bytes(0xEB0))
        at = [ENTRIES + 0x100 * i for i in range(len(modules))]
        self.put(HEAD, struct.pack("<Q", at[0] if at else HEAD))
        for i, (name, base, size) in enumerate(modules):
            raw = bytearray(0x68)
            following = at[i + 1] if i + 1 < len(at) else (HEAD if closed else at[0])
            struct.pack_into("<Q", raw, 0, following)
            struct.pack_into("<Q", raw, 0x30, base)
            struct.pack_into("<I", raw, 0x40, size)
            text = name.encode("utf-16-le")
            struct.pack_into("<HHIQ", raw, 0x58, len(text), len(text), 0, NAMES + 0x100 * i)
            self.put(at[i], bytes(raw))
            self.put(NAMES + 0x100 * i, text)
        if record:
            struct.pack_into("<IIIIII", self.phys, 0x2000, 1, 0, 0, *record[:3])
            struct.pack_into("<I", self.phys, 0x2018, record[3])
        for i, value in enumerate(pointers):
            struct.pack_into("<Q", self.phys, 0x2100 + 8 * i, value)

    def put(self, va, data):
        self.virt[va] = data

    def read_virt_or_none(self, va, size):
        for base, data in self.virt.items():
            if base <= va and va + size <= base + len(data):
                return data[va - base:va - base + size]
        return None

    def read_phys(self, pa, size):
        return bytes(self.phys[pa:pa + size])


ATI_SET = [("ati2dvag.dll", ATI, 0x84000), ("ati3duag.dll", ATI + 0x200000, 0x600000)]


def test_the_driver_the_device_record_points_into_draws():
    doc = dd.read(FakeDump([("ntoskrnl.exe", dd.KERNEL, 0x400000)] + ATI_SET,
                           (2560, 1440, 32, 1), [ATI + 0x10, ATI + 0x200010]), (2560, 1440, 32))
    assert doc["drawn_by"] == "ati2dvag.dll"
    assert doc["loaded"] == ["ati2dvag.dll", "ati3duag.dll"]


def test_the_vga_drivers_four_planes_are_read():
    doc = dd.read(FakeDump([("vga.dll", VGA, 0x9000)], (640, 480, 1, 4), [VGA + 8]), (640, 480, 4))
    assert doc["drawn_by"] == "vga.dll"


@pytest.mark.parametrize("dump, why", [
    (FakeDump(ATI_SET), "no device record"),
    (FakeDump(ATI_SET, (2560, 1440, 32, 1)), "no primary display driver"),
    (FakeDump([("ntoskrnl.exe", dd.KERNEL, 0x400000)], (2560, 1440, 32, 1)), "no display driver"),
    (FakeDump(ATI_SET + [("vga.dll", VGA + 0x800000, 0x9000)], (2560, 1440, 32, 1),
              [ATI + 8, VGA + 0x800008]), "ati2dvag.dll and vga.dll"),
])
def test_a_dump_that_does_not_answer_names_no_driver(dump, why):
    doc = dd.read(dump, (2560, 1440, 32))
    assert doc["drawn_by"] is None
    assert why in doc["reason"]


def test_a_list_that_does_not_close_is_not_read():
    with pytest.raises(dd.NotRead):
        dd.loaded_modules(FakeDump(ATI_SET, closed=False))


def test_an_unreadable_dump_exits_2_and_keeps_the_reason(tmp_path):
    bad, out = tmp_path / "x.elf", tmp_path / "o.json"
    bad.write_bytes(b"not a core" * 20)
    assert dd.main(["--dump", str(bad), "--mode", "640x480x4", "--out", str(out)]) == 2
    assert "not an ELF64" in json.loads(out.read_text())["reason"]


@pytest.mark.parametrize("run, mode, driver", [
    ("attr-r104-hawaii-link-20261230T014711Z", "2560x1440x32", "ati2dvag"),
    ("attr-r17-mc-only-20261230T060128Z", "640x480x4", "vga"),
])
def test_the_recorded_dumps(run, mode, driver):
    dump = RIG / "work" / "runs" / run / "pass-dump.elf"
    if not dump.is_file():
        pytest.skip("the dump of %s is not held here" % run)
    assert dd.main(["--dump", str(dump), "--mode", mode, "--expect", driver]) == 0
