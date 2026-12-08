r"""The console owner's rules, tested on the captured text, without a hive or a guest.

Which `Control\Video` slot owns the primary desktop is decided by a volatile registry view that only
the guest can report, so the reading of that report is the part worth pinning: getting it wrong is
how a 640x480 console came to be read as a 1280x1024 desktop once already.
"""
import importlib.util
from pathlib import Path

import pytest

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("console_owner", (RIG / "console-owner.py").as_posix())
co = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(co)

# Measured from work/runs/desktop3/evidence/WINDOWS/devicemap.txt, values unchanged.
MEASURED = r"""
HKEY_LOCAL_MACHINE\HARDWARE\DEVICEMAP\VIDEO
    \Device\Video0    REG_SZ    \Registry\Machine\System\CurrentControlSet\Control\Video\{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\0000
    MaxObjectNumber    REG_DWORD    0x4
    \Device\Video1    REG_SZ    \Registry\Machine\System\CurrentControlSet\Control\Video\{8B6D7859-A639-4A15-8790-7161976D057A}\0000
    \Device\Video4    REG_SZ    \Registry\Machine\System\CurrentControlSet\Control\Video\{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\0001
    \Device\Video3    REG_SZ    \Registry\Machine\System\CurrentControlSet\Control\Video\{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\0000
    VgaCompatible    REG_SZ    \Device\Video0
    \Device\Disc    REG_SZ    \REGISTRY\Machine\System\CurrentControlSet\Services\TSDDD\Device0
"""


def test_the_slots_are_read_in_the_order_the_guest_listed_them():
    got = co.video_map(MEASURED)
    assert set(got) == {"0", "1", "3", "4"}, "the capture lists Video0, Video1, Video4, Video3"
    assert got["4"].endswith("{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\\0001")
    assert got["3"].endswith("{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\\0000")


def test_the_non_device_lines_are_not_read_as_devices():
    got = co.video_map(MEASURED)
    assert "Disc" not in " ".join(got.values()).lower() or all(
        v.endswith(("\\0000", "\\0001")) for v in got.values()), \
        "the TSDDD line names a volume, not a display slot"
    assert "MaxObjectNumber" not in " ".join(got.values())


def test_the_console_is_the_device_declared_vga_compatible():
    assert co.console_number(co.video_map(MEASURED), MEASURED) == "0", (
        r"DEVICEMAP names \Device\Video0 as the VGA-compatible device, and the primary desktop "
        "follows that declaration rather than the order the devices were created")


def test_without_the_declaration_video0_is_still_the_console():
    text = MEASURED.replace("    VgaCompatible    REG_SZ    \\Device\\Video0\n", "")
    assert co.console_number(co.video_map(text), text) == "0"
    assert co.console_number({}, "") is None, "no capture, no claim about the console"


def test_a_devicemap_path_and_a_hive_slot_name_are_matched_by_the_same_rule():
    got = co.video_map(MEASURED)
    full = "{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\\0000"
    assert got["0"].lower().endswith(full.lower()), (
        "the hive spells the slot GUID and number; the capture prefixes it with the registry path, "
        "so the mark the report prints depends on this one comparison")


def test_the_utf16_the_capture_tool_writes_is_decoded(tmp_path):
    path = tmp_path / "devicemap.txt"
    path.write_bytes(MEASURED.encode("utf-16"))
    assert co.video_map(co.read_text(path))["0"].endswith("\\0000")
    path.write_bytes(MEASURED.encode("utf-8"))
    assert co.video_map(co.read_text(path))["0"].endswith("\\0000")


# Measured from work/runs/console-primary-20261208T161008Z/evidence/WINDOWS, values unchanged. The
# vendor devnode carries a `Control` subkey there because PnP started it; the VEN_1234 devnode carries
# none, because the device is not on the bus the loop boots with.
ENUM = r"""HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Enum\PCI\VEN_1002&DEV_67B0&SUBSYS_E285174B&REV_00

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Enum\PCI\VEN_1002&DEV_67B0&SUBSYS_E285174B&REV_00\3&267a616a&0&20
    DeviceDesc    REG_SZ    Standard VGA Graphics Adapter
    LocationInformation    REG_SZ    PCI bus 0, device 4, function 0
    Class    REG_SZ    Display
    Service    REG_SZ    ati2mtag
    ConfigFlags    REG_DWORD    0x0

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Enum\PCI\VEN_1002&DEV_67B0&SUBSYS_E285174B&REV_00\3&267a616a&0&20\Device Parameters
    VideoID    REG_SZ    {9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Enum\PCI\VEN_1002&DEV_67B0&SUBSYS_E285174B&REV_00\3&267a616a&0&20\Control
    ActiveService    REG_SZ    ati2mtag

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Enum\PCI\VEN_1234&DEV_1111&SUBSYS_11001AF4&REV_02\3&267a616a&0&10
    DeviceDesc    REG_SZ    Standard VGA Graphics Adapter
    Service    REG_SZ    vga
    ConfigFlags    REG_DWORD    0x1

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Enum\PCI\VEN_1234&DEV_1111&SUBSYS_11001AF4&REV_02\3&267a616a&0&10\Device Parameters
    VideoID    REG_SZ    {D7209A52-7F6C-4B06-86C5-89C6B17F3810}
"""

SLOTS = r"""HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Video\{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\0000
    InstalledDisplayDrivers    REG_MULTI_SZ    vga\0framebuf\0vga256\0vga64k
    VgaCompatible    REG_DWORD    0x1

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Video\{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\0000
    InstalledDisplayDrivers    REG_MULTI_SZ    ati2dvag
    VgaCompatible    REG_DWORD    0x0

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Video\{D7209A52-7F6C-4B06-86C5-89C6B17F3810}\0000
    InstalledDisplayDrivers    REG_MULTI_SZ    vga\0framebuf\0vga256\0vga64k
    VgaCompatible    REG_DWORD    0x1
"""

CONSOLE = "{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\\0000"
VENDOR = "{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\\0000"
PHANTOM = "{D7209A52-7F6C-4B06-86C5-89C6B17F3810}\\0000"


def test_each_slot_is_put_on_the_devnode_whose_videoid_names_it():
    got = co.read_from_text(SLOTS, MEASURED, ENUM)
    assert got["slot_owners"][VENDOR]["instance"].endswith("VEN_1002&DEV_67B0&SUBSYS_E285174B&REV_00\\3&267a616a&0&20")
    assert got["slot_owners"][PHANTOM]["instance"].endswith("VEN_1234&DEV_1111&SUBSYS_11001AF4&REV_02\\3&267a616a&0&10"), \
        "the VEN_1234 devnode has a slot of its own, and it is not the console's"


def test_the_console_slot_belongs_to_no_devnode():
    """The reading of 2026-12-08: the console is the legacy boot console, so no `Enum` edit reaches it."""
    got = co.read_from_text(SLOTS, MEASURED, ENUM)
    assert got["console"] == CONSOLE
    assert got["slot_owners"][CONSOLE] is None, "no devnode's VideoID is the console slot's GUID"


def test_a_control_subkey_is_how_a_capture_says_a_devnode_was_started():
    got = co.enum_devnodes(ENUM)
    card, phantom = got["{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}"], got["{D7209A52-7F6C-4B06-86C5-89C6B17F3810}"]
    assert card["started"] is True and card["service"] == "ati2mtag" and card["config_flags"] == 0
    assert phantom["started"] is False and phantom["service"] == "vga" and phantom["config_flags"] == 1


def test_the_sweep_line_names_the_console_the_vendor_slots_and_who_owns_it():
    line = co.sweep_line("console-primary", co.read_from_text(SLOTS, MEASURED, ENUM))
    assert "console=%s" % CONSOLE in line
    assert "{9AEF0D0F-...}\\0000:VgaCompatible=0" in line
    assert line.endswith("vendor-owns-console=no"), line


def test_a_run_without_a_devicemap_capture_says_so_and_claims_no_console():
    got = co.read_from_text(SLOTS, "", ENUM)
    assert got["console"] is None and "console=not captured" in co.sweep_line("older", got)
    assert co.slot_owners(got["slots"], got["devnodes"])[CONSOLE] is None


def test_a_vendor_slot_that_is_the_console_or_reads_one_is_what_the_sweep_is_looking_for():
    ati_console = MEASURED.replace("VgaCompatible    REG_SZ    \\Device\\Video0",
                                   "VgaCompatible    REG_SZ    \\Device\\Video3")
    assert co.read_from_text(SLOTS, ati_console, ENUM)["vendor_owns_console"] is True
    assert co.read_from_text(SLOTS.replace("ati2dvag\n    VgaCompatible    REG_DWORD    0x0",
                                           "ati2dvag\n    VgaCompatible    REG_DWORD    0x1"),
                             MEASURED, ENUM)["vendor_owns_console"] is True
    assert co.read_from_text(SLOTS, MEASURED, ENUM)["vendor_owns_console"] is False


def test_the_split_boots_hive_puts_the_console_on_no_devnode_and_claims_no_start():
    """The same reading from the collected hive, where it needs hivex and the run directory."""
    hivex = pytest.importorskip("hivex", reason="the hive reader needs python-hivex")
    run = RIG / "work/runs/console-split-20261207T140702Z/evidence/WINDOWS"
    if not (run / "system32/config/system").is_file():
        pytest.skip("the split run's collected hive is not on this machine")
    got = co.read_from(hivex.Hivex(str(run / "system32/config/system"), write=False),
                       co.read_text(run / "devicemap.txt"))
    assert got["console"] == CONSOLE and got["slot_owners"][CONSOLE] is None
    assert got["slot_owners"][VENDOR]["service"] == "ati2mtag"
    assert got["slot_owners"][VENDOR]["started"] is None, \
        "Control is volatile and gone at shutdown, so a hive cannot say who was started"
    assert got["vendor_owns_console"] is False
