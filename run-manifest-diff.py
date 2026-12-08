#!/usr/bin/env python3
"""Print what differs between run records, and what does not.

"The reset is the difference" was written into plan/0007 on 2026-12-08 and did not survive its own
manifest diff: neither of the two boots being compared had had the reset written, and the boot they
were compared with had run another channel. A claim that one thing is the difference is a claim about
every other field of the run record, and this prints those fields side by side so the claim is read
rather than asserted.

usage: run-manifest-diff.py RUN [RUN ...]        a bare name is a directory under work/runs
Exit: 0 when every record was read, 2 when one was not.
"""
import json
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent

# Read first, because they are the fields a display question is decided by. They are listed whether
# they differ or not; every other key is listed only when it differs, so a difference outside this
# list is never hidden by it.
FIRST = ("golden_sha256", "display_dll_sha256", "channel", "channel_source", "channel_sha256",
         "candidate_sha256", "display_dll", "startup_hook_sha256", "overlay_edit", "timeout_seconds")

# What names a run rather than describes what it booted. These differ between any two runs and say
# nothing about why the boots differed, so they are not listed.
IDENTITY = ("name", "nonce", "boot_id", "created", "started", "ended", "artifacts", "evidence",
            "evidence_manifest")


def load(run):
    """`(name, record)` for one run. A bare name is taken to be a directory under work/runs, exactly:
    a prefix matched three runs on 2026-12-08, two of them the same name prepared and then taken."""
    path = Path(run)
    if not path.is_dir() and not path.is_absolute():
        path = RIG / "work/runs" / run
    record = path / "run.json"
    if not record.is_file():
        raise OSError("%s holds no run.json" % path)
    return path.name, json.loads(record.read_text())


def canon(value):
    """A value as it is compared and printed: a digest by its first twelve characters, a path by its
    base name, anything else as one line of JSON. Two records that booted the same channel from
    different run directories are the same boot input, and the full paths would say otherwise."""
    if isinstance(value, str):
        if len(value) == 64 and all(c in "0123456789abcdef" for c in value):
            return value[:12]
        return Path(value).name if "/" in value else value
    return json.dumps(value, sort_keys=True)


def diff(records):
    """`[(field, same, [values])]`: the `FIRST` fields in order, then every other key that differs."""
    rows = []
    keys = [k for k in FIRST if any(k in r for _, r in records)]
    rest = set().union(*[r for _, r in records]) - set(FIRST) - set(IDENTITY)
    keys += sorted(k for k in rest
                   if len({canon(r.get(k, "<absent>")) for _, r in records}) > 1)
    for key in keys:
        values = [canon(r.get(key, "<absent>")) for _, r in records]
        rows.append((key, len(set(values)) == 1, values))
    return rows


def main(argv):
    if len(argv) < 2:
        print(__doc__.splitlines()[0] + "\nusage: run-manifest-diff.py RUN [RUN ...]", file=sys.stderr)
        return 2
    try:
        records = [load(run) for run in argv[1:]]
    except (OSError, ValueError) as why:
        print("a run record could not be read: %s" % why, file=sys.stderr)
        return 2
    width = max(len(f) for f, _, _ in diff(records))
    print("  ".join("%s" % name for name, _ in records))
    same = differing = 0
    for field, alike, values in diff(records):
        if alike:
            same += 1
            print("same  %-*s  %s" % (width, field, values[0]))
        else:
            differing += 1
            print("DIFF  %-*s  %s" % (width, field, " | ".join(
                "%s=%s" % (name[:14], value[:48]) for (name, _), value in zip(records, values))))
    print("-- %d of the fields read first is the same across these runs; %d field(s) differ; the runs' "
          "own names, times and artifact lists are not listed" % (same, differing))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
