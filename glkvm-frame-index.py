#!/usr/bin/env python3
"""Index the GLKVM frames that witness a boot, beside the judge's verdict for it (plan/0011).

A capture file says what the judge concluded. A frame says what the console showed. They are two
witnesses, and a pass whose frame L has not looked at is a pass L did not see, so each frame gets
its digest, its capture time, the boot log that carries its verdict, and what L read on screen.

The screen column is not derived. It is read from a companion notes file that L writes after
looking at the frames; a frame with no note says `unread`, which keeps a frame that was never
viewed from counting as a witness. Byte-identical frames are reported as one image seen twice,
which is what it means when two wedge attempts leave the same console behind.

Usage: glkvm-frame-index.py <FRAMES_DIR> [--evidence DIR] [--notes FILE] [--out FILE]
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

VERDICT = re.compile(r"outcome class: (\S+)")
QUIRK = re.compile(r"reset_action \S+ ([a-z-]+)")
NO_SMC = re.compile(r"\bno-smc\b")


def name_variants(row):
    """The labels one frame might be filed under, since the runbook's dir names and its --evidence
    labels drifted mid-session: lane O frames are `x1-ovmf`, their logs sit in `x1-o-boot`, and a
    recovery capture may be filed under the row it recovers (`x6b-recovery`)."""
    out = [row]
    for base in list(out):
        out.append(base.replace("-ovmf", "-o"))
        out.append(base.replace("-o", "-ovmf"))
        out.append(re.sub(r"-recovery$", "", base))
        out.append(re.sub(r"-recovery$", "", base) + "-boot")
        # A lane-O frame labelled `o0-ovmf` may be filed under the row's bare name, and a recovery
        # frame under the row it recovers. These are last-resort candidates, and the nearest-in-time
        # rule picks among them, so a bare name that also names a different boot (x3) only wins when
        # its log really is the one whose time sits beside this frame.
        out.append(re.sub(r"-(ovmf|o)$", "", base))

    m = re.fullmatch(r"(.+)-induce(\d*)", row)
    if m:
        out.append("%s/induce%s" % (m.group(1), m.group(2)))
    return sorted(set(out))


def candidate_logs(row, evidence):
    """Every log under the evidence dir that could carry this frame's verdict.

    A frame is taken per --evidence label, so a row called x3b belongs to x3b-boot/boot.log, and a
    wedge-attempt frame called x3b-induce1 belongs to x3b/induce1/boot.log. The P2 frames are the
    flat logs the acceptance loop writes. Each hit is reported with its path and its age relative
    to the frame, so a verdict is traced to a file rather than to L's memory of the run.
    """
    hits = []
    m = re.fullmatch(r"pre(\d+)", row)
    if m:
        flat = evidence / ("p2-%s-boot.log" % m.group(1))
        if flat.exists():
            hits.append(flat)
    for name in name_variants(row):
        for rel in ("%s/boot.log" % name, "%s.log" % name, "%s-boot/boot.log" % name):
            p = evidence / rel
            if p.exists() and p not in hits:
                hits.append(p)
    return hits


def verdict_of(paths, frame_mtime):
    """The verdict from the log whose time sits nearest the frame, which is what tells a row's own
    boot apart from a second boot of the same row (`x1-o-boot2`)."""
    scored = []
    for p in paths:
        body = p.read_text(errors="replace")
        m = VERDICT.search(body)
        if not m:
            continue
        q = QUIRK.search(body)
        quirk = q.group(1) if q else ("no-smc" if NO_SMC.search(body) else "")
        scored.append((abs(p.stat().st_mtime - frame_mtime), m.group(1), quirk, str(p)))
    if not scored:
        return None, "", None, None
    scored.sort()
    delta, verdict, quirk, log = scored[0]
    return verdict, quirk, log, int(delta)


def read_measures(frames_dir):
    """The measured screen state per frame, from glkvm-frame-crop.py, if that ran. A frame with no
    measure says `unmeasured` rather than borrowing another frame's state."""
    path = Path(frames_dir) / "crops" / "crop-measures.jsonl"
    out = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        out[r["frame"]] = r
    return out


def read_notes(path):
    """frame -> what L saw, from a tab-separated `frame<TAB>note` file."""
    notes = {}
    if not path or not Path(path).exists():
        return notes
    for line in Path(path).read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        frame, _, note = line.partition("\t")
        if note.strip():
            notes[frame.strip()] = note.strip()
    return notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("frames")
    ap.add_argument("--evidence", default="")
    ap.add_argument("--captures", default="")
    ap.add_argument("--notes", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    evidence = Path(a.evidence) if a.evidence else Path(a.frames).parent
    notes = read_notes(a.notes or Path(a.frames) / "glkvm-frames.notes.tsv")
    measures = read_measures(a.frames)
    captures = Path(a.captures) if a.captures else evidence.parent

    frames = sorted(Path(a.frames).glob("*.png"))
    rows = []
    for f in frames:
        row = f.stem
        paths = candidate_logs(row, evidence)
        verdict, quirk, log, delta = verdict_of(paths, f.stat().st_mtime)
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        capture = captures / ("linux-reference-amdgpu-%s.txt" % row)
        capture = capture if capture.exists() else None
        rows.append({
            "frame": f.name,
            "sha256": digest[:16],
            "bytes": f.stat().st_size,
            "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(f.stat().st_mtime)),
            "verdict": verdict,
            "quirk": quirk,
            "boot_log": log,
            "boot_log_delta_s": delta,
            "other_logs": len(paths) - 1 if log else len(paths),
            "capture": capture.name if capture else None,
            "capture_sha256": hashlib.sha256(capture.read_bytes()).hexdigest()[:16] if capture else None,
            "screen": notes.get(f.name, "unread"),
            "console": (measures.get(f.name) or {}).get("console", "unmeasured"),
            "text_rows": (measures.get(f.name) or {}).get("text_rows"),
            "crop": (measures.get(f.name) or {}).get("crop"),
            "video_w": (measures.get(f.name) or {}).get("video_w"),
            "video_h": (measures.get(f.name) or {}).get("video_h"),
            "crop_sha256": (measures.get(f.name) or {}).get("crop_sha256"),
        })

    seen = {}
    for r in rows:
        seen.setdefault(r["sha256"], []).append(r["frame"])
    for r in rows:
        r["same_image_as"] = [x for x in seen[r["sha256"]] if x != r["frame"]]

    if a.out:
        Path(a.out).write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    print("%-24s %-20s %7s  %-6s %-9s %-16s %s"
          % ("frame", "captured_utc", "bytes", "verdict", "log?", "screen measured", "L saw"))
    for r in rows:
        print("%-24s %-20s %7d  %-6s %-9s %-16s %s"
              % (r["frame"], r["captured_utc"], r["bytes"], r["verdict"] or "-",
                 "yes" if r["boot_log"] else "none", r["console"], r["screen"]))
    unread = [r["frame"] for r in rows if r["screen"] == "unread"]
    judged = [r for r in rows if r["verdict"]]
    paired = [r for r in rows if r["verdict"] and r["console"] != "unmeasured"]
    dark_fail = sum(1 for r in paired if r["console"] == "black" and r["verdict"] != "pass")
    lit_pass = sum(1 for r in paired if r["console"] != "black" and r["verdict"] == "pass")
    mismatch = [r["frame"] for r in paired if (r["console"] == "black") != (r["verdict"] != "pass")]
    print("-- %d frame(s), %d distinct image(s), %d with a judged verdict, %d unread, "
          "%d frame(s) with no capture digest" % (
              len(rows), len(seen), len(judged), len(unread),
              sum(1 for r in rows if not r["capture_sha256"])))
    print("   screen and verdict both measured on %d frame(s): %d dark-and-not-pass, "
          "%d text-and-pass, %d disagree (%s)"
          % (len(paired), dark_fail, lit_pass, len(mismatch), ", ".join(mismatch) or "none"))
    for group in [g for g in seen.values() if len(g) > 1]:
        print("   same image: %s" % " = ".join(group))
    if unread:
        print("   unread: %s" % ", ".join(unread))
    return 0


if __name__ == "__main__":
    sys.exit(main())
