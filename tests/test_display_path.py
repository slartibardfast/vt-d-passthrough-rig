r"""The display-path claim's rules, tested on captured text and no guest.

The claim exists because a line that said `ati2dvag.dll mapped` was read as an ATI-rendered desktop
on three boots whose console belonged to the in-box VGA driver. The line's job is now to say whose
console it was, so the shapes the campaign has measured are pinned here: the vendor driver on a slot
that is not the console, which must not satisfy an expectation, and the vendor driver on the console
slot, which must. The third case keeps the lane honest: a run whose captures cannot answer is not a
pass, and neither is a slot that names the driver in the registry while the module never mapped.
"""
import importlib.util
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, (RIG / file).as_posix())
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lv = load("load_verify", "load-verify.py")
# The grader's own reader object: patching anything else would test a copy of the module.
co = lv.co

# Measured from work/runs/stepped-union-r3-20261206T211958Z/evidence/WINDOWS.
INBOX_CONSOLE = "{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\\0000"
ATI_ATTACHED = "{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\\0000"

SLOTS = r"""HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Video\{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\0000
    InstalledDisplayDrivers    REG_MULTI_SZ    vga\0framebuf\0vga256\0vga64k
    VgaCompatible    REG_DWORD    0x1

HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Video\{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\0000
    InstalledDisplayDrivers    REG_MULTI_SZ    ati2dvag
    VgaCompatible    REG_DWORD    0x1
"""

DEVICEMAP_INBOX = r"""HKEY_LOCAL_MACHINE\HARDWARE\DEVICEMAP\VIDEO
    \Device\Video0    REG_SZ    \Registry\Machine\System\CurrentControlSet\Control\Video\{23A77BF7-ED96-40EC-AF06-9B1F4867732A}\0000
    \Device\Video3    REG_SZ    \Registry\Machine\System\CurrentControlSet\Control\Video\{9AEF0D0F-2356-4E54-9833-53DAB38FD7CC}\0000
    VgaCompatible    REG_SZ    \Device\Video0
"""

DEVICEMAP_ATI_CONSOLE = DEVICEMAP_INBOX.replace(
    "VgaCompatible    REG_SZ    \\Device\\Video0", "VgaCompatible    REG_SZ    \\Device\\Video3")

KD_ATI_MAPPED = ("[22:30:12] MODULE LOAD pid=0x80800000 base=0xfffffadfaaf49000 name=ati2mtag.sys\n"
                 "[22:30:14] MODULE LOAD pid=0x80800000 base=0xfffff97fff483000 name=\\WINDOWS\\System32\\ati2dvag.dll\n"
                 "[22:30:14] MODULE LOAD pid=0x80800000 base=0xfffff97fff483000 name=\\WINDOWS\\System32\\vga.dll\n")
KD_NO_ATI = ("[22:30:12] MODULE LOAD pid=0x80800000 base=0xfffffadfaaf49000 name=ati2mtag.sys\n"
             "[22:30:14] MODULE LOAD pid=0x80800000 base=0xfffff97fff483000 name=\\WINDOWS\\System32\\vga.dll\n")


def run_dir(tmp_path, slots_text=None, devicemap_text=DEVICEMAP_INBOX, hive=False, name="run"):
    run = tmp_path / name
    windows = run / "evidence" / "WINDOWS"
    (windows / "system32" / "config").mkdir(parents=True, exist_ok=True)
    if devicemap_text is not None:
        (windows / "devicemap.txt").write_text(devicemap_text)
    if slots_text is not None:
        (windows / "control-video.txt").write_text(slots_text)
    if hive:
        (windows / "system32" / "config" / "system").write_bytes(b"not a hive; the test patches the reader")
    return run


def grade(tmp_path, kd, expect, **files):
    run = run_dir(tmp_path, **files)
    claim = lv.Claim("display-path", bool(expect))
    lv.grade_display(kd, run, claim, expect)
    return claim


def test_the_console_is_named_by_the_captures_the_guest_left(tmp_path):
    claim = grade(tmp_path, KD_ATI_MAPPED, None, slots_text=SLOTS)
    assert claim.state == "MEASURED"
    assert "ati2dvag.dll mapped" in claim.detail
    assert "console %s loads vga+framebuf+vga256+vga64k" % INBOX_CONSOLE in claim.detail, claim.detail


def test_a_mapped_module_on_a_non_console_slot_does_not_satisfy_the_expectation(tmp_path):
    claim = grade(tmp_path, KD_ATI_MAPPED, "ati2dvag", slots_text=SLOTS)
    assert claim.state == "FAIL"
    assert "expected ati2dvag.dll to own the console and to be mapped" in claim.detail
    assert "console-owner.py" in claim.remedy, "the remedy has to name the tool that answers it"


def test_the_vendor_slot_on_the_console_satisfies_it(tmp_path):
    claim = grade(tmp_path, KD_ATI_MAPPED, "ati2dvag",
                  slots_text=SLOTS, devicemap_text=DEVICEMAP_ATI_CONSOLE)
    assert claim.state == "PASS", claim.detail
    assert "console %s loads ati2dvag" % ATI_ATTACHED in claim.detail


def test_a_slot_that_names_the_driver_without_the_module_mapping_is_not_a_session(tmp_path):
    """The registry can claim a driver the session never loaded, and that is not proof either."""
    claim = grade(tmp_path, KD_NO_ATI, "ati2dvag",
                  slots_text=SLOTS, devicemap_text=DEVICEMAP_ATI_CONSOLE)
    assert claim.state == "FAIL", claim.detail
    assert "ati2dvag.dll opened" in claim.detail or "never mapped" in claim.detail, claim.detail


def test_a_run_that_cannot_answer_is_not_a_pass(tmp_path):
    """The no-hollow-green case: an unreadable witness is reported as unwitnessed, not as success."""
    for files in ({}, {"slots_text": None}, {"devicemap_text": None}):
        claim = grade(tmp_path, KD_ATI_MAPPED, "ati2dvag", **files)
        assert claim.state == "UNWITNESSED", "%s read %s" % (files, claim.state)
        assert "cannot be attested" in claim.remedy
        assert "control-video.txt" in claim.remedy, "the remedy names the capture the run needs"


def test_the_capture_is_read_as_the_two_witnesses_it_is(tmp_path):
    """DEVICEMAP says which device the system declared; the slot list says what that device loads."""
    read = co.read_from_text(SLOTS, DEVICEMAP_INBOX)
    assert read["console"] == INBOX_CONSOLE
    assert read["console_video"] == "\\Device\\Video0"
    assert read["slots"][ATI_ATTACHED]["drivers"] == ["ati2dvag"]
    assert read["slots"][ATI_ATTACHED]["console"] is False
    assert co.read_from_text(SLOTS, DEVICEMAP_ATI_CONSOLE)["console_drivers"] == ["ati2dvag"]


def test_a_hive_only_run_still_answers_through_the_hive(tmp_path, monkeypatch):
    """The runs taken before this capture exists carry only the hive, and their receipts still read."""
    hive_obj = _ati_inbox_hive()
    monkeypatch.setattr(co, "hivex",
                        type("Fake", (), {"Hivex": staticmethod(lambda path: hive_obj)}))
    run = run_dir(tmp_path, slots_text=None, hive=True)
    claim = lv.Claim("display-path", True)
    lv.grade_display(KD_ATI_MAPPED, run, claim, "ati2dvag")
    assert claim.state == "FAIL", claim.detail
    assert "console %s loads vga+framebuf+vga256+vga64k" % INBOX_CONSOLE in claim.detail


def test_a_bound_frame_is_read_by_the_name_the_producer_writes(tmp_path):
    """The claim has to read the artifact the capture tool makes, or every captured run reads empty."""
    run = run_dir(tmp_path, slots_text=SLOTS)
    (run / "feed").mkdir()
    (run / "feed" / "feed.jsonl").write_text('{"file": "feed-010203.png", "signal": true}\n')
    claim = lv.Claim("frame", False)
    lv.grade_frame(run, claim)
    assert claim.state == "MEASURED" and "unattempted" in claim.detail, claim.detail
    (run / "snapshot-feed-010203.png").write_bytes(b"desktop")
    claim = lv.Claim("frame", False)
    lv.grade_frame(run, claim)
    assert claim.state == "PASS", claim.detail
    assert "snapshot-feed-010203.png" in claim.detail and "stream ledger" in claim.detail, claim.detail


def test_the_walk_is_read_once_and_the_report_shares_it():
    """`report()` and the grader take the same reading, so a fix cannot land in one of them alone."""
    calls = []
    real = co.slot_claims

    def counted(h, cs, vmap, who):
        calls.append(1)
        return real(h, cs, vmap, who)

    co.slot_claims = counted
    try:
        co.read_from(_ati_inbox_hive(), DEVICEMAP_INBOX)
    finally:
        co.slot_claims = real
    assert len(calls) == 1, "the console reading walks the hive once"


# --- a hive in memory, so the fallback path is testable without a hive file --------------------

class Val:
    def __init__(self, key, typ, raw):
        self.key, self.typ, self.raw = key, typ, raw


class Node:
    def __init__(self, name):
        self.name, self.kids, self.vals = name, [], []

    def add(self, name):
        for k in self.kids:
            if k.name.lower() == name.lower():
                return k
        n = Node(name)
        self.kids.append(n)
        return n

    def set(self, key, typ, raw):
        self.vals.append(Val(key, typ, raw))


class FakeHive:
    """The subset of `hivex` the console reader uses."""

    def __init__(self):
        self.root_node = Node("")

    def root(self):
        return self.root_node

    def node_children(self, node):
        return node.kids

    def node_name(self, node):
        return node.name

    def node_values(self, node):
        return node.vals

    def value_key(self, v):
        return v.key

    def value_value(self, v):
        return v.typ, v.raw


def multi(items):
    return 7, ("\0".join(items) + "\0").encode("utf-16-le")


def dword(n):
    return 4, n.to_bytes(4, "little")


def _ati_inbox_hive():
    h = FakeHive()
    h.root_node.add("Select").set("Current", *dword(1))
    video = h.root_node.add("ControlSet001").add("Control").add("Video")
    for slot, (drivers, vga) in ((INBOX_CONSOLE, (["vga", "framebuf", "vga256", "vga64k"], 1)),
                                 (ATI_ATTACHED, (["ati2dvag"], 1))):
        guid, number = slot.split("\\")
        node = video.add(guid).add(number)
        node.set("InstalledDisplayDrivers", *multi(drivers))
        node.set("VgaCompatible", *dword(vga))
    return h
