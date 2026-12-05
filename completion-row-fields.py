#!/usr/bin/env python3
"""Read one step-log line or one tool report and print the brief v4 fields as a single tab-separated line.

Kept out of the shell scripts on purpose: the fields are nested and the quoting of an inline program inside
a command substitution costs more care than the extraction is worth. A row's whole summary is one call.
"""
import json
import sys

STEP_FIELDS = ["branch", "completed", "completion_ms", "completion_measured_ms", "completion_bound",
               "witnesses_early", "witnesses_with_signal", "first_sample_us", "hold", "watch",
               "halted_ms", "scope_at_write", "poll_ffffffff_reads", "exit"]
TOOL_FIELDS = ["completed", "completion_ms", "completion_measured_ms", "completion_bound",
               "witnesses_early", "witnesses_with_signal", "first_sample_us", "loop_period_us_median",
               "loop_period_us_max", "rounds", "ffffffff_reads", "span_ms"]


def dig(obj, dotted):
    v = obj
    for part in dotted.split("."):
        if not isinstance(v, dict):
            return None
        v = v.get(part)
    return v


def finals(doc, key):
    ws = dig(doc, key) or []
    return ",".join("%s=%s" % (w.get("id"), w.get("final")) for w in ws if w.get("id") != "W0")


def live(doc, key):
    """How many signal witnesses are still sitting on the value they held before the write."""
    ws = dig(doc, key) or []
    return sum(1 for w in ws if w.get("signal") and w.get("before") == w.get("final"))


def main():
    kind, path = sys.argv[1], sys.argv[2]
    try:
        doc = json.load(open(path))
    except Exception as exc:
        print("\t".join(["unreadable:%s" % type(exc).__name__] * 30))
        return 1
    if kind == "step":
        out = ["" if doc.get(k) is None else json.dumps(doc.get(k)) if isinstance(doc.get(k), dict)
               else str(doc.get(k)) for k in STEP_FIELDS]
        out += [finals(doc, "completion_witnesses"), str(live(doc, "completion_witnesses")),
                str(len(doc.get("actions") or [])),
                ",".join(str(a.get("cmd", "").split(" ")[0]) for a in (doc.get("actions") or []))]
    elif kind == "tool":
        out = ["" if dig(doc, "completion_watch." + k) is None else str(dig(doc, "completion_watch." + k))
               for k in TOOL_FIELDS]
        out += [finals(doc, "completion_watch.witnesses"), str(live(doc, "completion_watch.witnesses")),
                str(dig(doc, "bif_reset_en")), str(dig(doc, "bios_scratch_7"))]
    else:
        print("unknown kind %r" % kind)
        return 2
    print("\t".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
