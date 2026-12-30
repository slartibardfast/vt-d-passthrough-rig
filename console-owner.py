#!/usr/bin/env python3
r"""Say which display device owns the console, and what each candidate slot claims.

A photographed desktop and a `videoctl.txt` line can both be true and still disagree, because the
picture is the console device's framebuffer and several devices can exist. `HARDWARE\DEVICEMAP\VIDEO`
holds the slots' order: its `\Device\Video0` names the `Control\Video\{GUID}\NNNN` slot opened first,
and each slot says which user-mode display driver it names and whether it is the VGA-compatible one.
That mapping is volatile, so it is never in the hive file on disk and has to come from the in-guest
capture the startup hook exported.

The tool prints three things and marks the console: the class nodes the devnode is bound to, every
`Control\Video` slot with its drivers, and which slot `\Device\Video0` names. Read together they turn
"the desktop is 640x480" into "the console was given to this slot and not that one".

It also says which devnode each slot belongs to. A devnode's `Device Parameters\VideoID` names its
slot's GUID, and on 2026-12-08 that mapping showed the console slot belongs to no devnode at all: it
is the legacy boot console, `vga.sys` with `framebuf.dll`, so no edit under `Enum` can move it. An
earlier report called it "the in-box console", and that was read as an adapter's slot, which is the
mistake this line exists to stop.

The console slot is a registry fact, and it does not say who draws the desktop: on 2026-12-30 it named
the VGA slot while `ati2dvag` was drawing. `desktop-drawer.py` reads that from a dump.

usage: console-owner.py --system <SYSTEM hive> --devicemap <devicemap.txt>
       console-owner.py --sweep <runs-dir>     one line per run that holds a collected hive
Needs hivex: `sudo apt install python3-hivex`, or /tmp/opencode/venv-hivex/bin/python.
"""
import argparse
import importlib.util
import re
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent
sys.path.insert(0, str(RIG))

try:
    import hivex
except ImportError:  # the parse below is testable without it
    hivex = None

_spec = importlib.util.spec_from_file_location("rg", (RIG / "registration_graft.py").as_posix())
rg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rg)

CLASS_WANT = ("DriverDesc", "InfPath", "InfSection", "Service", "Class", "MatchingDeviceId",
              "InstalledDisplayDrivers", "VgaCompatible")
SLOT_WANT = ("DriverDesc", "InstalledDisplayDrivers", "VgaCompatible",
             "DefaultSettings.XResolution", "DefaultSettings.YResolution",
             "DefaultSettings.BitsPerPixel")
VENDOR_DISPLAY = "ati2dvag"
DEVNODE_WANT = ("DeviceDesc", "Service", "ConfigFlags", "LocationInformation")


def read_text(path):
    """`reg.exe` writes UTF-16 with a byte-order mark, the startup hook's other captures do not."""
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8", "replace")


def video_map(devicemap_text):
    """`{device number: slot path}` from a `reg.exe` export of DEVICEMAP\\VIDEO."""
    found = {}
    for line in devicemap_text.splitlines():
        m = re.match(r"\s*\\Device\\Video(\d+)\s+REG_SZ\s+(.*Video\\\{[0-9A-Fa-f-]+\}\\\d+)", line)
        if m:
            found[m.group(1)] = m.group(2).strip()
    return found


def console_number(video_map_, devicemap_text):
    r"""Which `\Device\VideoN` the system declared VGA-compatible, if it declared one.

    DEVICEMAP carries a `VgaCompatible` string naming the device, and the primary desktop follows
    that device, so which one is named is the whole answer to who owns the console.
    """
    for line in devicemap_text.splitlines():
        m = re.match(r"\s*VgaCompatible\s+REG_SZ\s+(\\Device\\Video\d+)", line)
        if m:
            return m.group(1)[-1]
    return "0" if "0" in video_map_ else None


PROFILE_WANT = ("Attach.ToDesktop", "DefaultSettings.XResolution", "DefaultSettings.YResolution",
                "DefaultSettings.BitsPerPel", "DefaultSettings.VRefresh")


def profile_slots(h, cs):
    """`{guid: {slot: values}}` from the hardware profile, which is where the desktop mode lives.

    Reading `Control\Video` alone says which driver a slot loads; it does not say whether the slot
    opens on the desktop or at what size. A boot in this rig asked its attached adapter for
    2560x1440x32@59 and the session fell back to the VGA console at 640x480x4, and the request lived
    here, where nothing was reading. A slot absent from this subtree opens no desktop at all.
    """
    cfg = rg.descend(h, [cs, "Control", "IDConfigDB", "CurrentConfig"])
    m = rg.value_map(h, cfg)
    profile = "%04d" % rg.decode(h, m["default"]) if "default" in m else "0001"
    root = rg.descend(h, [cs, "Hardware Profiles", profile, "System", "CurrentControlSet",
                          "Control", "VIDEO"])
    out = {"profile": profile, "slots": {}}
    for guid in h.node_children(root) or []:
        for slot in h.node_children(guid) or []:
            got = values(h, slot, PROFILE_WANT)
            if got:
                out["slots"]["%s\\%s" % (h.node_name(guid), h.node_name(slot))] = got
    return out


def values(h, node, only=None):
    out = {}
    for v in h.node_values(node) or []:
        name = h.value_key(v)
        if only and name not in only:
            continue
        out[name] = rg.decode(h, v)
    return out


def devnode(instance, got, started):
    """One devnode as both readers return it, so the hive and the text cannot drift.

    `started` is True or False from the in-guest capture, and None from a hive: `Control` is a
    volatile subkey, present while the guest runs and gone when the hive is flushed at shutdown.
    """
    return {"instance": instance, "service": got.get("Service"),
            "desc": got.get("DeviceDesc"), "location": got.get("LocationInformation"),
            "config_flags": got.get("ConfigFlags"), "started": started}


def hive_devnodes(h, cs):
    """`{VideoID: devnode}` for every PCI devnode that carries a `VideoID`, read from the hive.

    A collected hive cannot say whether a devnode was started, so `started` is None here; the
    in-guest `Enum\\PCI` capture is the witness for that.
    """
    out = {}
    pci = rg.descend(h, [cs, "Enum", "PCI"])
    for dev in h.node_children(pci) if pci is not None else []:
        for inst in h.node_children(dev) or []:
            params = rg.child(h, inst, "Device Parameters")
            if params is None:
                continue
            videoid = values(h, params, ("VideoID",)).get("VideoID")
            if videoid:
                instance = "%s\\%s" % (h.node_name(dev), h.node_name(inst))
                out[str(videoid).upper()] = devnode(instance, values(h, inst, DEVNODE_WANT), None)
    return out


def enum_devnodes(text):
    """`hive_devnodes`' shape from the startup hook's `reg.exe query /s` export of `Enum\\PCI`.

    The keys are absolute, a devnode's `VideoID` sits under its `Device Parameters` subkey, and the
    values are indented under the key they belong to.
    """
    values_of, videoid_of, started = {}, {}, set()
    current = None
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if line and not line[0].isspace() and line.upper().startswith("HKEY_"):
            current = line.strip()
            upper = current.upper()
            if upper.endswith("\\CONTROL") and "\\ENUM\\PCI\\" in upper:
                started.add(current[:-len("\\Control")])
            continue
        m = re.match(r"\s+(\S+)\s+REG_\S+\s+(.*)$", line)
        if not m or current is None:
            continue
        name, value = m.group(1), m.group(2).strip()
        if current.upper().endswith("\\DEVICE PARAMETERS"):
            if name == "VideoID":
                videoid_of.setdefault(current[:-len("\\Device Parameters")], value)
        else:
            values_of.setdefault(current, {})[name] = value
    out = {}
    for instance, videoid in videoid_of.items():
        got = dict(values_of.get(instance, {}))
        try:
            got["ConfigFlags"] = int(got["ConfigFlags"], 0) if "ConfigFlags" in got else None
        except ValueError:
            got["ConfigFlags"] = None
        out[videoid.upper()] = devnode(instance, got, instance in started)
    return out


def slot_owners(claims, devnodes):
    """`{slot: the devnode whose VideoID names it, or None}`."""
    return {full: devnodes.get(full.split("\\")[0].upper())
            for full in claims}


def vendor_owns_console(claims):
    """True when a slot that loads the vendor display driver is the console or reads `VgaCompatible=1`."""
    return any(VENDOR_DISPLAY in claim["drivers"] and (claim["console"] or claim["vga_compatible"] == 1)
               for claim in claims.values())


def sweep_line(name, reading):
    """One run on one line: the console, the vendor slots' `VgaCompatible`, and who owns the console."""
    console = reading["console"] or "not captured"

    def tag(full):
        guid, number = full.split("\\")
        return "{%s-...}\\%s" % (guid[1:9], number)
    vendor = " ".join("%s:VgaCompatible=%s" % (tag(full), reading["slots"][full]["vga_compatible"])
                      for full in sorted(reading["slots"])
                      if VENDOR_DISPLAY in reading["slots"][full]["drivers"]) or "none"
    return "%-40s console=%s vendor-slots=%s vendor-owns-console=%s" % (
        name, console, vendor, "yes" if vendor_owns_console(reading["slots"]) else "no")


def sweep(runs):
    """Print `sweep_line` for every run under `runs` that holds a collected hive. Returns a count.

    A run whose hive cannot be opened is named and skipped rather than silently dropped, because a
    sweep that quietly reads fewer runs than exist is the shape of a false "none".
    """
    read = failed = 0
    for hive in sorted(Path(runs).glob("*/evidence/WINDOWS/system32/config/system")):
        name = hive.parts[-6]
        try:
            h = hivex.Hivex(str(hive), write=False)
            devicemap = hive.parents[2] / "devicemap.txt"
            text = read_text(devicemap) if devicemap.is_file() else ""
            print(sweep_line(name, read_from(h, text)))
            read += 1
        except Exception as why:  # a broken hive is a finding about that run, not about the sweep
            print("%-40s unreadable: %s" % (name, why))
            failed += 1
    return read, failed


class OwnerUnavailable(Exception):
    """The console cannot be read from what the run carries. The reason is the remedy."""


def slot_claims(h, cs, vmap, who):
    """`{slot: {"drivers": [...], "vga_compatible": ..., "console": bool}}`.

    The report this tool prints and the line `load-verify.py` grades are one reading, so the walk
    lives here once. The distinction the grader is missing is between a slot that owns the console
    and a slot that merely loads the vendor driver: `['vga','framebuf','vga256','vga64k']` with
    `VgaCompatible=1` on the console device is the legacy boot console, which belongs to no devnode,
    and an `ati2dvag` slot elsewhere
    in the map is an adapter attached to the desktop, which is a different claim about the desktop.
    """
    video = rg.descend(h, [cs, "Control", "Video"])
    if video is None:
        raise OwnerUnavailable("the hive has no %s\\Control\\Video subtree" % cs)
    out = {}
    for guid in sorted(h.node_children(video) or [], key=lambda g: h.node_name(g)):
        for slot in h.node_children(guid) or []:
            if h.node_name(slot) == "Video":
                continue
            full = "%s\\%s" % (h.node_name(guid), h.node_name(slot))
            got = values(h, slot, SLOT_WANT)
            drivers = got.get("InstalledDisplayDrivers")
            out[full] = {
                "drivers": drivers if isinstance(drivers, list) else ([drivers] if drivers else []),
                "vga_compatible": got.get("VgaCompatible"),
                "console": vmap.get(who, "").lower().endswith(full.lower()),
                "values": got,
            }
    return out


def reg_query_slots(text):
    """`{slot: {"drivers": [...], "vga_compatible": int-or-None}}` from a `reg.exe query /s` export.

    The hive is the wrong witness for this: `Control\\Video` is volatile, the rig's own rule for a
    volatile fact is to ask the running guest, and a grader that needs `hivex` cannot attest anything
    in the venv its tests run in. So the guest is asked, with the same `reg.exe` the DEVICEMAP capture
    already uses, and this reads what it wrote. The keys are absolute and the values are indented
    under them; a `REG_MULTI_SZ` prints its members separated by a literal `\\0`.
    """
    out = {}
    slot = None
    for line in text.splitlines():
        key = line.strip()
        if not line.startswith(" ") and key.upper().startswith("HKEY_"):
            tail = key.split("\\Control\\Video\\", 1)
            slot = tail[1] if len(tail) == 2 and "\\" in tail[1] else None
            if slot:
                out.setdefault(slot, {"drivers": [], "vga_compatible": None})
            continue
        if slot is None:
            continue
        m = re.match(r"\s+(\S+)\s+REG_(\S+)\s+(.*)$", line)
        if not m:
            continue
        name, typ, value = m.group(1), m.group(2), m.group(3).strip()
        if name == "InstalledDisplayDrivers":
            out[slot]["drivers"] = [d for d in value.split("\\0") if d.strip()]
        elif name == "VgaCompatible":
            try:
                out[slot]["vga_compatible"] = int(value, 0)
            except ValueError:
                out[slot]["vga_compatible"] = None
    return out


def read_from_text(slots_text, devicemap_text, enum_text=None):
    """`read_from`'s shape from the `reg.exe` captures, so no hive and no interpreter package is needed.

    `enum_text` is the hook's export of `Enum\\PCI`; without it the slot owners are simply unknown.
    """
    vmap = video_map(devicemap_text)
    who = console_number(vmap, devicemap_text)
    claims = {}
    for full, claim in reg_query_slots(slots_text).items():
        claim["console"] = vmap.get(who, "").lower().endswith(full.lower())
        claims[full] = claim
    if not claims:
        raise OwnerUnavailable("the capture names no Control\\Video slot")
    console = next((k for k, v in claims.items() if v["console"]), None)
    devnodes = enum_devnodes(enum_text) if enum_text else {}
    return {"control_set": None,
            "console_video": ("\\Device\\Video%s" % who) if who is not None else None,
            "console": console,
            "console_drivers": claims[console]["drivers"] if console else [],
            "slots": claims,
            "devnodes": devnodes,
            "slot_owners": slot_owners(claims, devnodes),
            "vendor_owns_console": vendor_owns_console(claims),
            "witness": "control-video.txt"}


def read_from(h, text):
    """The console reading from an open hive and DEVICEMAP text, the part that needs no guest."""
    cs = rg.current_control_set(h)
    vmap = video_map(text)
    who = console_number(vmap, text)
    claims = slot_claims(h, cs, vmap, who)
    console = next((k for k, v in claims.items() if v["console"]), None)
    devnodes = hive_devnodes(h, cs)
    return {"control_set": cs,
            "console_video": ("\\Device\\Video%s" % who) if who is not None else None,
            "console": console,
            "console_drivers": claims[console]["drivers"] if console else [],
            "slots": claims,
            "devnodes": devnodes,
            "slot_owners": slot_owners(claims, devnodes),
            "vendor_owns_console": vendor_owns_console(claims)}


def console_owner(system, devicemap):
    """`read_from` over the two files a run leaves behind. Raises `OwnerUnavailable` if it cannot."""
    if hivex is None:
        raise OwnerUnavailable("hivex is not importable: install it with `sudo apt install "
                               "python3-hivex`, or run the grader with an interpreter that has it")
    for path in (system, devicemap):
        if not Path(path).is_file():
            raise OwnerUnavailable("%s is not a file" % path)
    return read_from(hivex.Hivex(str(system)), read_text(devicemap))


def report(system, devicemap):
    """Print the three views and the console mark. Returns the console slot, or None."""
    if hivex is None:
        print("hivex is not importable: `sudo apt install python3-hivex`, or run this with "
              "/tmp/opencode/venv-hivex/bin/python", file=sys.stderr)
        return None
    h = hivex.Hivex(str(system))
    cs = rg.current_control_set(h)
    text = read_text(devicemap)
    vmap = video_map(text)
    who = console_number(vmap, text)

    print("control set: %s" % cs)
    print("\n== DEVICEMAP\\VIDEO ==")
    for number in sorted(vmap, key=int):
        mark = "   <== declared VGA-compatible, and the console" if number == who else ""
        print("   \\Device\\Video%s -> %s%s" % (number, vmap[number], mark))

    print("\n== the 290X devnode's class binding ==")
    pci = rg.descend(h, [cs, "Enum", "PCI"])
    bound = None
    for dev in h.node_children(pci) or []:
        if "VEN_1002&DEV_67B0" not in h.node_name(dev).upper():
            continue
        for inst in h.node_children(dev) or []:
            got = values(h, inst, ("Driver",))
            if "Driver" in got:
                bound = got["Driver"]
                print("   %s\\%s\n     Driver = %s"
                      % (h.node_name(dev), h.node_name(inst), bound))

    print("\n== the display class nodes ==")
    cls = rg.descend(h, [cs, "Control", "Class", rg.DISPLAY_CLASS])
    for sub in sorted(h.node_children(cls) or [], key=lambda s: h.node_name(s)):
        print("   %s" % h.node_name(sub))
        for key, got in sorted(values(h, sub, CLASS_WANT).items()):
            print("       %-26s %s" % (key, got))
        if bound and h.node_name(sub).lower() == str(bound).lower().split("\\")[-1]:
            print("       <== the node the devnode is bound to")

    prof = profile_slots(h, cs)
    print("\n== the hardware profile (profile %s): who opens a desktop, and at what mode ==" %
          prof["profile"])
    if not prof["slots"]:
        print("   (no profile slots: nothing opens a desktop through this profile)")
    marked = False
    for name, got in sorted(prof["slots"].items()):
        mode = "%sx%sx%s@%s" % (got.get("DefaultSettings.XResolution"), got.get("DefaultSettings.YResolution"),
                                got.get("DefaultSettings.BitsPerPel"), got.get("DefaultSettings.VRefresh"))
        print("   %s  Attach.ToDesktop=%s  mode=%s"
              % (name, got.get("Attach.ToDesktop"), mode))
        if vmap.get(who, "").lower().endswith(name.lower()):
            marked = True
            print("       <== this is the console slot")
    if not marked:
        print("   the console slot %s has no entry here: nothing asks for it, so it opens as the "
              "fallback rather than as a chosen desktop" % (vmap.get(who) or "unknown"))

    print("\n== every Control\\Video slot, and what it claims ==")
    claims = slot_claims(h, cs, vmap, who)
    owners = slot_owners(claims, hive_devnodes(h, cs))
    console = None
    for full, claim in sorted(claims.items()):
        print("   %s%s" % (full, "   <== THE CONSOLE" if claim["console"] else ""))
        if claim["console"]:
            console = full
        owner = owners.get(full)
        if owner:
            print("       %-30s %s  Service=%s  ConfigFlags=%s  started=%s"
                  % ("belongs to the devnode", owner["instance"], owner["service"],
                     owner["config_flags"],
                     {True: "yes", False: "no"}.get(owner["started"], "unknown from a hive")))
        else:
            print("       %-30s no PCI devnode carries this VideoID" % "belongs to")
        for key in SLOT_WANT:
            if key in claim["values"]:
                print("       %-30s %s" % (key, claim["values"][key]))
    if console is None:
        print("   no slot matched the console device; the capture may be from another boot")
    elif owners.get(console):
        print("the console %s is the devnode %s" % (console, owners[console]["instance"]))
    else:
        print("the console %s belongs to no devnode: it is the legacy boot console, which no edit "
              "under Enum can move" % console)
    return console


def main():
    p = argparse.ArgumentParser(prog="console-owner.py", description=__doc__.splitlines()[0])
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--system", type=Path,
                     help="the SYSTEM hive read back from the run, evidence/WINDOWS/system32/config/system")
    how.add_argument("--sweep", type=Path, metavar="RUNS",
                     help="a runs directory: one line per run under it that holds a collected hive")
    p.add_argument("--devicemap", type=Path,
                   help="the in-guest DEVICEMAP\\VIDEO capture, evidence/WINDOWS/devicemap.txt")
    a = p.parse_args()
    if a.sweep is not None:
        if hivex is None:
            print("hivex is not importable: `sudo apt install python3-hivex`, or run this with an "
                  "interpreter that has it", file=sys.stderr)
            return 2
        read, failed = sweep(a.sweep)
        print("-- %d run(s) read, %d unreadable" % (read, failed))
        return 0 if read else 3
    if a.devicemap is None:
        p.error("--system needs --devicemap")
    for path in (a.system, a.devicemap):
        if not path.is_file():
            print("%s is not a file; run ./run-experiment.sh for the run first" % path,
                  file=sys.stderr)
            return 2
    return 0 if report(a.system, a.devicemap) else 1


if __name__ == "__main__":
    sys.exit(main())
