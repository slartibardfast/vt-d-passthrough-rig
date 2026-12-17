#!/usr/bin/env python3
"""map-pins.py - pin a map's sites to the image bytes, and check the pins against the image.

A map is a derived reading of one image: xpdm-map.py's entry-point map; register-census.py's
register sites; smc-message-map.py's message call sites. A map can drift from the image it was
read from (a moved site, a changed immediate) without anything noticing. This tool turns each
map row (image sha256, address, expected bytes, name) into a pin file under fixtures/map-pins/;
one generic test loads every pin file and checks the bytes at each address in the image named by
sha256, so regenerating a map and its pins makes a moved site fail the test.

Pin file (fixtures/map-pins/<kind>-<image sha256 prefix>.tsv):
  # map-pins kind <kind> image <sha256> path <relative image path>
  # columns: image_sha256  address  name  bytes_hex
  <sha256>\t0x<address VA>\t<name>\t<8 or fewer bytes, hex>

The three map kinds and the address column they carry:
  xpdm          xpdm-map.py: address column is module-relative (+0xRVA); VA = image base + RVA
  regs          register-census.py: site column is a preferred VA
  smc-messages  smc-message-map.py: site column is a preferred VA
Each distinct address is pinned once (rows sharing an address join their names); the expected
bytes are the image bytes at that address (up to 8).

Usage: map-pins.py emit --kind xpdm|regs|smc-messages --image PATH --map MAP [--out PATH]
       map-pins.py check --pins-dir DIR
"""
import argparse
import collections
import hashlib
import os
import struct
import sys

RIG = os.path.dirname(os.path.abspath(__file__))
PINS_DIR = os.path.join(RIG, "fixtures", "map-pins")
PIN_BYTES = 8


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def pe_base(image_bytes):
    pe = struct.unpack_from("<I", image_bytes, 0x3C)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", image_bytes, opt)[0]
    return struct.unpack_from("<Q" if magic == 0x20B else "<I", image_bytes, opt + 24)[0]


def rva2off_file(image_bytes, va):
    pe = struct.unpack_from("<I", image_bytes, 0x3C)[0]
    nsec = struct.unpack_from("<H", image_bytes, pe + 6)[0]
    opt = pe + 24
    optsz = struct.unpack_from("<H", image_bytes, pe + 20)[0]
    base = pe_base(image_bytes)
    rva = va - base
    for i in range(nsec):
        o = opt + optsz + i * 40
        vsz, secva, rsz, ro = struct.unpack_from("<IIII", image_bytes, o + 8)
        if secva <= rva < secva + max(vsz, rsz):
            return ro + (rva - secva) if rva - secva < rsz else None
    return None


def map_rows(kind, map_path):
    """(address_va, name) pairs from a map TSV."""
    rows = []
    base = None
    with open(map_path) as f:
        for line in f:
            if line.startswith("#"):
                if kind == "xpdm" and base is None and " base 0x" in line:
                    base = int(line.split(" base 0x")[1].split()[0], 16)
                continue
            if line.startswith("address\t") or line.startswith("site\t"):
                continue
            if not line.strip():
                continue
            p = line.rstrip("\n").split("\t")
            if kind == "xpdm":
                addr = int(p[0], 16) if not p[0].startswith("+0x") else int(p[0][3:], 16)
                rows.append((addr, p[1]))
            elif kind == "regs":
                if p[0] == "-" or not p[0].startswith("0x"):
                    continue
                name = p[5] if len(p) > 5 and p[5] else p[1]
                rows.append((int(p[0], 16), name))
            elif kind == "smc-messages":
                if not p[0].startswith("0x"):
                    continue
                name = "%s %s %s" % (p[1], p[3], p[4])
                rows.append((int(p[0], 16), name.strip()))
            else:
                raise SystemExit("unknown map kind %r" % kind)
    if kind == "xpdm":
        if base is None:
            raise SystemExit("xpdm map header carries no base")
        img = open(map_path)  # base comes from the map's own header
        rows = [(base + rva, name) for rva, name in rows]
    return rows


def emit(kind, image_path, map_path, out_path=None):
    img = open(image_path, "rb").read()
    sha = hashlib.sha256(img).hexdigest()
    rows = map_rows(kind, map_path)
    by_addr = collections.OrderedDict()
    for addr, name in rows:
        by_addr.setdefault(addr, []).append(name)
    lines = ["# map-pins kind %s image %s path %s" % (
        kind, sha, os.path.relpath(image_path, RIG))]
    lines.append("image_sha256\taddress\tname\tbytes_hex")
    for addr in sorted(by_addr):
        off = rva2off_file(img, addr)
        if off is None:
            continue
        data = img[off:off + PIN_BYTES]
        name = ";".join(sorted(set(by_addr[addr])))
        lines.append("%s\t0x%x\t%s\t%s" % (sha, addr, name, data.hex()))
    out = out_path or os.path.join(PINS_DIR, "%s-%s.tsv" % (kind, sha[:8]))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, out)
    return out, len(by_addr)


def load_pins(pins_dir=PINS_DIR):
    """[(pin_path, kind, sha, image_hint, [(address, name, bytes)])]."""
    out = []
    for fn in sorted(os.listdir(pins_dir)):
        if not fn.endswith(".tsv"):
            continue
        path = os.path.join(pins_dir, fn)
        kind = sha = hint = None
        pins = []
        with open(path) as f:
            for line in f:
                if line.startswith("# map-pins"):
                    parts = line.split()
                    kind = parts[parts.index("kind") + 1]
                    sha = parts[parts.index("image") + 1]
                    hint = parts[parts.index("path") + 1]
                    continue
                if line.startswith("#") or line.startswith("image_sha256\t"):
                    continue
                p = line.rstrip("\n").split("\t")
                pins.append((int(p[1], 16), p[2], bytes.fromhex(p[3])))
        out.append((path, kind, sha, hint, pins))
    return out


def verify_pins(pins_dir=PINS_DIR, image_root=RIG):
    """Check every pin file against the image named by its sha256.

    Returns (checked, skipped, problems): problems are (pin_path, address, name, reason).
    """
    checked = 0
    skipped = []
    problems = []
    for path, kind, sha, hint, pins in load_pins(pins_dir):
        image_path = os.path.join(image_root, hint) if hint else None
        if not image_path or not os.path.isfile(image_path):
            skipped.append((path, sha, "image %s (%s) is absent" % (sha[:8], hint)))
            continue
        img = open(image_path, "rb").read()
        if hashlib.sha256(img).hexdigest() != sha:
            problems.append((path, None, None,
                             "image %s digest does not match the pin's sha256" % image_path))
            continue
        for addr, name, want in pins:
            off = rva2off_file(img, addr)
            got = img[off:off + len(want)] if off is not None else b""
            if got != want:
                problems.append((path, addr, name,
                                 "bytes differ: want %s got %s" % (
                                     want.hex(), got.hex() if off is not None else "unmapped")))
                continue
            checked += 1
    return checked, skipped, problems


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    sub = ap.add_subparsers(dest="cmd")
    e = sub.add_parser("emit")
    e.add_argument("--kind", required=True, choices=("xpdm", "regs", "smc-messages"))
    e.add_argument("--image", required=True)
    e.add_argument("--map", required=True)
    e.add_argument("--out", default=None)
    c = sub.add_parser("check")
    c.add_argument("--pins-dir", default=PINS_DIR)
    try:
        a = ap.parse_args(argv[1:])
    except SystemExit:
        return 2
    if a.cmd == "emit":
        out, n = emit(a.kind, a.image, a.map, a.out)
        print("wrote %s (%d pins)" % (out, n))
        return 0
    if a.cmd == "check":
        checked, skipped, problems = verify_pins(a.pins_dir)
        for path, sha, why in skipped:
            print("skip %s: %s" % (os.path.basename(path), why))
        for path, addr, name, why in problems[:50]:
            where = "0x%x %s" % (addr, name) if addr is not None else (name or "?")
            print("FAIL %s %s: %s" % (os.path.basename(path), where, why))
        print("checked %d pins, %d skipped files, %d problems" % (
            checked, len(skipped), len(problems)))
        return 1 if problems else 0
    print("usage: map-pins.py emit|check ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
