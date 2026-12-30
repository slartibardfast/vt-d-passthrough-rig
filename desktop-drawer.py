#!/usr/bin/env python3
r"""Say which display driver draws the desktop, from a guest memory dump taken while it stood.

A slot's place in `HARDWARE\DEVICEMAP\VIDEO` does not say who draws: on 2026-12-30 the device map named
the in-box VGA slot on a boot whose session had unloaded `vga.dll` and was drawing through `ati2dvag`.
dc ruled that day that the proof of a vendor-drawn desktop is the driver loaded and drawing in a dump.
Two readings answer it, and both must agree:

  loaded   the kernel's own module list (PsLoadedModuleList, found through the KDBG block) names the
           display driver;
  drawing  win32k's device record for the session's mode (a GDIINFO: raster, width, height, depth,
           planes) sits in a structure that carries pointers into that driver's image.

The verdict is `drawn by <driver>`, or `not read` with the reason. A record that carries pointers into two
primary drivers is not read as either.

usage: desktop-drawer.py --dump <pass-dump.elf> --mode 2560x1440x32 [--expect ati2dvag] [--out <json>]
Run it with ./venv/bin/python: the dump reader needs capstone and unicorn.
Exit 0 when a driver was read (and is the expected one), 1 when it is another, 2 when nothing was read.
"""
import argparse
import json
import struct
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent
sys.path.insert(0, str(RIG))
import emulate_dump as ed  # noqa: E402

KERNEL = 0xFFFFF80001000000
# A primary display driver opens the device. The ATI 3D and capability modules only accompany ati2dvag.
PRIMARY = ("ati2dvag.dll", "vga.dll", "vga256.dll", "vga64k.dll", "framebuf.dll")
COMPANION = ("ati2cqag.dll", "atikvmag.dll", "ati3duag.dll", "ativvaxx.dll")
SPAN = 0x1000


class NotRead(Exception):
    """The dump does not answer. The text says what was missing."""


def module_list_head(dump):
    """The address of PsLoadedModuleList, from the debugger data block inside the kernel image."""
    for off in range(0, 0x800000, 0x1000):
        page = dump.read_virt_or_none(KERNEL + off, 0x1000)
        at = page.find(b"KDBG") if page else -1
        while at >= 0:
            block = dump.read_virt_or_none(KERNEL + off + at - 0x10, 0x50)
            if block and struct.unpack_from("<Q", block, 0x18)[0] == KERNEL:
                return struct.unpack_from("<Q", block, 0x48)[0]
            at = page.find(b"KDBG", at + 1)
    raise NotRead("no KDBG block in the kernel image")


def loaded_modules(dump):
    """`[(name, base, size)]` by walking the list until it closes on its head."""
    head = module_list_head(dump)
    link = dump.read_virt_or_none(head, 8)
    out, seen = [], set()
    while link:
        entry = struct.unpack("<Q", link)[0]
        if entry == head:
            return out
        if entry in seen:
            break
        seen.add(entry)
        raw = dump.read_virt_or_none(entry, 0x68)
        if not raw:
            break
        base, = struct.unpack_from("<Q", raw, 0x30)
        size, = struct.unpack_from("<I", raw, 0x40)
        length, _, _, buf = struct.unpack_from("<HHIQ", raw, 0x58)
        name = dump.read_virt_or_none(buf, length) if 0 < length < 512 else None
        out.append(((name or b"").decode("utf-16-le", "replace").split("\\")[-1].lower(), base, size))
        link = raw[:8]
    raise NotRead("the module list does not close after %d entries" % len(out))


def device_records(dump, mode, modules, chunk=1 << 24):
    """Every device record of `mode`, as `{"at": pa, "pointers": {module: count}}`."""
    # packed pixels are BPP bits in one plane; the in-box VGA driver's 16 colours are one bit in four planes
    wants = [struct.pack("<IIII", mode[0], mode[1], bits, planes)
             for bits, planes in {(mode[2], 1), (1, mode[2])}]
    return [r for want in wants for r in find_records(dump, want, modules, chunk)]


def find_records(dump, want, modules, chunk):
    out = []
    for beg, end, _ in dump.loads:
        pa = beg
        while pa < end:
            data = dump.read_phys(pa, min(chunk + len(want), end - pa))
            at = data.find(want)
            while 0 <= at < chunk:
                # ulTechnology is three words before the width, and 1 is a raster display
                tech = dump.read_phys(pa + at - 12, 4) if pa + at - 12 >= beg else None
                if tech and struct.unpack("<I", tech)[0] == 1:
                    lo = max(beg, (pa + at - SPAN) & ~7)
                    near = dump.read_phys(lo, min(2 * SPAN, end - lo))
                    count = {}
                    for value in struct.unpack("<%dQ" % (len(near) // 8), near[:len(near) & ~7]):
                        for name, base, size in modules:
                            if base <= value < base + size:
                                count[name] = count.get(name, 0) + 1
                    out.append({"at": "0x%x" % (pa + at), "pointers": count})
                at = data.find(want, at + 1)
            pa += chunk
    return out


def read(dump, mode):
    modules = loaded_modules(dump)
    display = [m for m in modules if m[0] in PRIMARY + COMPANION]
    records = device_records(dump, mode, display)
    doc = {"mode": "%dx%dx%d" % mode, "loaded": [m[0] for m in display], "records": records,
           "drawn_by": None}
    drivers = {n for r in records for n in r["pointers"] if n in PRIMARY}
    if not doc["loaded"]:
        doc["reason"] = "no display driver this tool knows is in the module list"
    elif not records:
        doc["reason"] = "no device record of this mode"
    elif len(drivers) != 1:
        doc["reason"] = "the device records point into %s" % (" and ".join(sorted(drivers)) or
                                                              "no primary display driver")
    else:
        doc["drawn_by"] = drivers.pop()
        doc["reason"] = "loaded, and the device record of the mode points into it"
    return doc


def main(argv=None):
    p = argparse.ArgumentParser(prog="desktop-drawer.py", description=__doc__.splitlines()[0])
    p.add_argument("--dump", type=Path, required=True)
    p.add_argument("--mode", required=True, help="the session's mode, WxHxBPP, from videoctl.txt")
    p.add_argument("--expect", help="the driver that must draw, e.g. ati2dvag")
    p.add_argument("--out", type=Path, help="keep the reading, so it outlives the dump")
    a = p.parse_args(argv)
    try:
        mode = tuple(int(v) for v in a.mode.lower().split("x"))
        if len(mode) != 3:
            raise ValueError
    except ValueError:
        p.error("--mode is WxHxBPP, for example 2560x1440x32")
    try:
        dump = ed.GuestDump(a.dump)
        try:
            doc = read(dump, mode)
        finally:
            dump.close()
    except (OSError, ed.DumpError, NotRead) as why:
        doc = {"mode": a.mode, "loaded": [], "records": [], "drawn_by": None, "reason": str(why)}
    doc["dump"] = str(a.dump)
    text = json.dumps(doc, indent=1, sort_keys=True)
    print(text)
    if a.out:
        a.out.write_text(text + "\n")
    if doc["drawn_by"] is None:
        return 2
    want = (a.expect or doc["drawn_by"]).lower()
    return 0 if doc["drawn_by"] == (want if want.endswith(".dll") else want + ".dll") else 1


if __name__ == "__main__":
    sys.exit(main())
