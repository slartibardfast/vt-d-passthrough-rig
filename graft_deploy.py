#!/usr/bin/env python3
"""Verify a mounted graft destination and record its rollback evidence."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(path):
    stat = path.stat()
    return {"device": stat.st_dev, "inode": stat.st_ino, "size": stat.st_size}


def volume_source(mount):
    """What block device backs this mount point, as the kernel sees it.

    The deployment record used to say only that a hash matched at a path. That is enough for the wrong
    volume to satisfy it: on 2026-12-07 a build left five read-only attachments stacked at one mount
    point, so `--verify-mounted` checked whichever image happened to be on top. The digest comparison
    still caught it, since a variant's driver differs from the union's, but the record could not say
    which volume it had read. This makes the record say so, and it never raises: a verify that dies on
    its own bookkeeping is worse than one that records less.
    """
    try:
        got = subprocess.run(["findmnt", "-n", "-o", "SOURCE,FSTYPE", "--target", str(mount)],
                             capture_output=True, text=True)
    except OSError:
        return "unknown"
    lines = [l.strip() for l in got.stdout.splitlines() if l.strip()]
    if got.returncode != 0 or not lines:
        return "unknown"
    head = lines[0].split()
    source = head[0]
    # A loop device names nothing a reader recognises. The image behind it does, and the kernel keeps
    # that mapping, so the record can say which file was read rather than which node carried it.
    if source.startswith("/dev/loop"):
        try:
            backing = Path("/sys/block/%s/loop/backing_file" % source.split("/")[-1]).read_text().strip()
            if backing:
                return "%s (%s)" % (source, backing)
        except OSError:
            pass
    return lines[0]


def verify_files(built, mount, rollback):
    for path in (built, rollback):
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"not a regular file: {path}")
    destination = mount / "drv" / "ati2mtag.sys"
    if not destination.is_file() or destination.is_symlink():
        raise ValueError(f"missing regular deployed driver: {destination}")
    built_hash = sha256(built)
    deployed_hash = sha256(destination)
    if built_hash != deployed_hash:
        raise ValueError("deployed driver hash differs from the built candidate")
    return {
        "destination": "drv/ati2mtag.sys",
        "built": str(built),
        "built_sha256": built_hash,
        "built_identity": identity(built),
        "deployed_sha256": deployed_hash,
        "deployed_identity": identity(destination),
        "rollback": str(rollback),
        "rollback_sha256": sha256(rollback),
        "rollback_identity": identity(rollback),
        "mount": str(mount),
        "mount_identity": identity(mount),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-mounted", action="store_true", required=True)
    parser.add_argument("--built", required=True, type=Path)
    parser.add_argument("--mount", required=True, type=Path)
    parser.add_argument("--record", required=True, type=Path)
    parser.add_argument("--rollback", type=Path)
    args = parser.parse_args(argv)
    rollback = args.rollback or args.record.parent / "rollback-ati2mtag.sys"
    mounted = subprocess.run(
        ["mountpoint", "-q", str(args.mount)], capture_output=True).returncode == 0
    if not mounted:
        # Text that tells someone what to do next has to name the means, because a reader who is
        # already stuck does not also have to invent the command. The offset is derived here rather
        # than assumed, since a wrong offset mounts the MBR and reads a hash of nothing.
        raise ValueError(
            f"not a mounted filesystem: {args.mount}; attach a channel image read-only with "
            f"`sudo mkdir -p {args.mount} && sudo mount -o ro,loop,offset=$(python3 "
            f"{Path(__file__).resolve().parent / 'partition-offset.py'} <channel-image>) "
            f"<channel-image> {args.mount}`, or build and record a variant image in one step with "
            f"`./channel-image.sh --variant <name> --run <run-dir> --mount {args.mount}`")
    record = verify_files(args.built, args.mount, rollback)
    record["volume"] = volume_source(args.mount)
    args.record.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.record.with_name(args.record.name + ".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n")
    temporary.replace(args.record)
    print(f"PASS deployment: sha256 {record['deployed_sha256']}; rollback recorded; "
          f"read from {record['volume']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f"INCONCLUSIVE: {error}", file=sys.stderr)
        sys.exit(30)
