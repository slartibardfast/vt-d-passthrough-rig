#!/usr/bin/env python3
"""Photograph the card's real output while a run is holding, and record whether it is live.

The rig has no console: QEMU answers "There is no console to take a screendump from" for a
passthrough GPU, so the GLKVM's HDMI input is the only instrument that sees what the 290X drives.
`glkvm-eyes.py` takes one frame after a fixed settle, and a boot reaches output at a time nobody
can predict, so a single frame is usually the KVM's own "No HDMI signal detected" card.

One frame is not enough anyway. A frame that never changes is equally well explained by the KVM
holding its last picture, so each frame is recorded with the `<video>` element's own `paused` and
`currentTime`, and two frames a known distance apart are what let a later reader say the stream ran
rather than that a picture sat there. `videoWidth` and `videoHeight` are recorded too, but they are
the timing the KVM's HDMI input detected, not the guest's desktop mode: a run whose guest reports
640x480 can sit on a 1280x1024 link, and `videoctl.txt` from inside the guest is what says which.

Needs an interpreter with `websocket` and `PIL` (on this machine, `/usr/bin/python3`), and
`GLKVM_PASS` in the environment. The credential is never read from a file and never written to one.

usage: feed-capture.py <run-dir> [max-seconds] [--snapshot] [--until-signal N] [--ready-file PATH]
       feed-capture.py <run-dir> --bind-snapshot
       feed-capture.py <run-dir> --audit
  --snapshot  copy the last frame with signal to the run directory's top level, where
              desktop-evidence.py looks when it binds a frame to the verdict record
              every frame that carries signal is also written as feed/frame-<time>.png, the
              stream's own pixels at the link's size; the photograph feed/feed-<time>.png is
              the KVM's page, with the stream scaled to fit it
  --ready-file  write PATH once the page and the stream are live and the next thing is a frame;
              the launcher waits for it before it starts the guest
  --audit     say whether the first photographed frame precedes the guest's start
"""
import argparse
import base64
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

RIG = Path(__file__).resolve().parent
sys.path.insert(0, str(RIG))

# The browser bridge needs `websocket`, which the rig's test venv does not carry, so the import is
# guarded and the failure is named the way `registration_graft.py` names a missing hivex: the rules
# below are testable without a browser, and a run without the bridge has to say what to install.
NEEDS = ("the feed bridge needs the `websocket` package: run this with /usr/bin/python3, or add it "
         "with ./venv/bin/pip install websocket-client")
try:
    from cdp import Cdp, get_ws_url  # noqa: E402

    # The login lives in glkvm-eyes.py. Its file name has a hyphen, so it is loaded by path rather
    # than imported by name: the endpoint's field names and the meanings of its replies were
    # measured once, and restating them here would give the rig two places to be wrong about the
    # same thing.
    _spec = importlib.util.spec_from_file_location("glkvm_eyes", (RIG / "glkvm-eyes.py").as_posix())
    eyes = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(eyes)
except ImportError as exc:
    BRIDGE = "%s (%s)" % (NEEDS, exc)
else:
    BRIDGE = None

STATE = ("(() => {const v=document.querySelector('video');"
         "if(!v) return JSON.stringify({error:'no video element'});"
         "return JSON.stringify({w:v?v.videoWidth:0,h:v?v.videoHeight:0,"
         "rs:v.readyState,paused:v.paused,t:v.currentTime,"
         "text:document.body.innerText.slice(0,80)})})()")

def observe(c):
    """The `<video>` element's own report of the stream, as a dict."""
    raw = c.ev(STATE).get("result", {}).get("value", "{}")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"error": "the page answered %r" % raw[:120]}


def sidecar(frame, when, state):
    """One recorded line per photographed frame.

    `paused` and `current_time` are kept even when they look redundant: they are the pair that
    separates a stream that ran from a picture that sat there, and a reader who has only the two
    PNG files cannot tell those apart.
    """
    return {"file": frame, "captured_utc": when,
            "video_width": state.get("w"), "video_height": state.get("h"),
            "readystate": state.get("rs"), "paused": state.get("paused"),
            "current_time": state.get("t"), "page_text": state.get("text"),
            "signal": has_signal(state)}


def has_signal(state):
    """True when the KVM is carrying pixels rather than its own no-signal card."""
    return bool(state and state.get("w") and state.get("rs", 0) >= 2 and not state.get("paused"))


# The stream's own pixels, at the size the KVM detected on its input. The page photograph is 444
# by 355 on this machine, because that is the size the KVM's layout gives the element while the
# link is 1280 by 1024, so eight pixels in nine were gone before a frame was read. The frames of
# 2026-12-08 showed a desktop's layout and nothing finer, and whether the stripes across its
# text were on the panel or came from the KVM's encoder at 282 kbps could not be told from them.
NATIVE = ("(() => {const v=document.querySelector('video');"
          "if(!v||!v.videoWidth||!v.videoHeight) return null;"
          "const c=document.createElement('canvas');c.width=v.videoWidth;c.height=v.videoHeight;"
          "c.getContext('2d').drawImage(v,0,0);"
          "return c.toDataURL('image/png');})()")


def native(c, path):
    """The stream's own pixels at the link's size, written beside the photograph; None without them.

    A page that gives none is not the capture's failure: the photograph is still taken, and the
    ledger line says the frame has no copy at the link's size rather than leaving a reader to look.
    """
    value = c.ev(NATIVE).get("result", {}).get("value")
    if not isinstance(value, str) or not value.startswith("data:image/png;base64,"):
        return None
    Path(path).write_bytes(base64.b64decode(value.split(",", 1)[1]))
    return Path(path).name


def place_snapshot(run, frame):
    """Put a photographed frame where the verdict producer's snapshot glob finds it.

    `desktop-evidence.py` binds a frame from the run directory's top level, and the capture lands
    under `feed/`. Naming the copy here keeps the two paths from drifting apart by hand each time.
    """
    dest = Path(run) / ("snapshot-%s" % Path(frame).name)
    dest.write_bytes(Path(frame).read_bytes())
    return dest


def keeps_going(now, deadline, with_signal, until_signal):
    """Whether to take another frame.

    The rule used to be hard-wired: stop once three frames carry signal. That is a wait-for-signal rule,
    and the launcher calls this during a hold, so a 600 s hold ended up with frames from its first minute
    and the held session was never photographed. The default is now the whole window, and a caller that
    is only waiting for the card to wake up says so with `until_signal`.
    """
    if now >= deadline:
        return False
    return not until_signal or with_signal < until_signal


# Seconds between frames. A card that has not woken is photographed every two seconds for its first
# two minutes, because the window a console reading is judged on is the guest's first ten: whether the
# legacy console showed before any vendor driver ran. On 2026-12-08 the first frame of both boots of
# that day came about 40 s after the guest started, with the miniport's file already open. After the
# window an idle link is photographed as rarely as before, and a live one every twenty seconds.
IDLE_FAST, IDLE_SLOW, WAKE_WINDOW, SIGNAL_GAP = 2, 25, 120, 20


def gap(with_signal, elapsed):
    """Seconds to wait before the next frame, given whether the last one carried signal."""
    if with_signal:
        return SIGNAL_GAP
    return IDLE_FAST if elapsed < WAKE_WINDOW else IDLE_SLOW


def arm(path):
    """Say from the capture's own side that the page and the stream are live and a frame is next.

    The launcher waits for this file before it starts the guest, which is what puts the guest's first
    second inside the photographed window rather than before it. The time written is the one the run
    record carries as `feed_started`.
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
    return Path(path).read_text().strip()


def audit(run):
    """Whether the first photographed frame precedes the guest. Prints the times; None when unknown."""
    run = Path(run)
    ledger, record = run / "feed" / "feed.jsonl", run / "run.json"
    if not ledger.is_file() or not record.is_file():
        print("no feed ledger or no run record under %s" % run, file=sys.stderr)
        return None
    rows = [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()]
    if not rows:
        print("the ledger holds no frame", file=sys.stderr)
        return None
    data = json.loads(record.read_text())
    first = rows[0]["captured_utc"]
    woke = next((r["captured_utc"] for r in rows if r.get("signal")), "none")
    started, armed = data.get("started"), data.get("feed_started", "not recorded")
    print("first frame %s; first frame with signal %s; feed armed %s; guest started %s"
          % (first, woke, armed, started or "not recorded"))
    if not started:
        return None
    return first < started


def capture(c, out, limit, log=print, until_signal=0):
    """Photograph frames until the limit passes, or until `until_signal` of them carry signal."""
    out.mkdir(parents=True, exist_ok=True)
    ledger = out / "feed.jsonl"
    records = []
    with ledger.open("a") as fh:
        deadline = time.time() + limit
        began = time.time()
        with_signal = 0
        while keeps_going(time.time(), deadline, with_signal, until_signal):
            state = observe(c)
            when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            name = "feed-%s.png" % time.strftime("%H%M%S", time.gmtime())
            frame = out / name
            c.shot(str(frame))
            rec = sidecar(name, when, state)
            # A frame carrying signal is also kept at the link's size, under a name of its own.
            rec["native"] = native(c, out / name.replace("feed-", "frame-", 1)) if has_signal(state) else None
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            records.append(rec)
            log("  %s  link %sx%s readyState=%s paused=%s t=%.1f  %s"
                % (name, state.get("w"), state.get("h"), state.get("rs"), state.get("paused"),
                   state.get("t") or 0.0, str(state.get("text", ""))[:48].replace("\n", " ")))
            if has_signal(state):
                with_signal += 1
            time.sleep(gap(has_signal(state), time.time() - began))
    return records


def main():
    p = argparse.ArgumentParser(prog="feed-capture.py", description=__doc__.splitlines()[0])
    p.add_argument("run", help="the run directory to photograph into")
    p.add_argument("limit", nargs="?", type=float, default=600.0,
                   help="seconds to keep watching for a signal (default 600)")
    p.add_argument("--until-signal", type=int, default=0,
                   help="stop once this many frames carry signal; 0, the default, photographs the whole "
                        "window, which is what a hold needs")
    p.add_argument("--snapshot", action="store_true",
                   help="copy the last frame with signal to the run top level for the verdict")
    p.add_argument("--bind-snapshot", action="store_true",
                   help="place the last frame with signal from the ledger and photograph nothing; "
                        "the launcher calls this after it stops a capture that ran out of hold, so "
                        "the naming rule stays in this file rather than being copied into the shell")
    p.add_argument("--ready-file", metavar="PATH",
                   help="write PATH once the page and the stream are live and a frame is next; the "
                        "launcher waits for it before it starts the guest")
    p.add_argument("--audit", action="store_true",
                   help="say whether the first photographed frame precedes the guest's start, and "
                        "exit 0 if it does, 1 if it does not, 2 if the run cannot say")
    a = p.parse_args()
    if a.audit:
        before = audit(a.run)
        return 2 if before is None else (0 if before else 1)
    if a.bind_snapshot:
        # The launcher's teardown path: the hold ended or the guest left, so bind whatever the
        # capture already recorded and say plainly if it recorded nothing carrying signal.
        run = Path(a.run)
        ledger = run / "feed" / "feed.jsonl"
        if not ledger.is_file():
            print("no feed ledger at %s: nothing was photographed for this run" % ledger,
                  file=sys.stderr)
            return 2
        good = [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()]
        good = [r for r in good if r.get("signal")]
        if not good:
            print("the ledger holds no frame carrying signal; nothing to bind", file=sys.stderr)
            return 3
        dest = place_snapshot(run, run / "feed" / good[-1]["file"])
        print("snapshot bound from the ledger: %s" % dest)
        return 0
    if BRIDGE:
        print(BRIDGE, file=sys.stderr)
        return 2
    if "GLKVM_PASS" not in os.environ:
        print("GLKVM_PASS is not set; the feed answers with its own login card without it",
              file=sys.stderr)
        return 2
    run = Path(a.run)
    if not run.is_dir():
        print("%s is not a run directory; %s" % (run, NEEDS), file=sys.stderr)
        return 2
    try:
        c = Cdp(get_ws_url())
    except OSError as exc:
        print("no browser on 127.0.0.1:9222 to show the feed: start the headless Chromium the rig "
              "documents, then retry (%s)" % exc, file=sys.stderr)
        return 2
    c.nav(eyes.URL + "/login")
    answer = eyes.login(c)
    print("login:", json.dumps(answer)[:120], flush=True)
    # The endpoint's reply arrives as the page's own JSON text, not as an object, and a guard that
    # expected a dict refused a working credential and stopped the capture before it took a frame.
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except json.JSONDecodeError:
            answer = {}
    if not (isinstance(answer, dict) and answer.get("ok")):
        print("the feed refused the credential; check GLKVM_USER and GLKVM_PASS", file=sys.stderr)
        return 2
    c.nav(eyes.URL + "/#/kvm")
    time.sleep(8)
    if a.ready_file:
        print("armed at %s" % arm(a.ready_file), flush=True)
    records = capture(c, run / "feed", a.limit, until_signal=a.until_signal)
    good = [r for r in records if r["signal"]]
    print("captured %d frame(s), %d carrying signal; ledger %s"
          % (len(records), len(good), run / "feed" / "feed.jsonl"))
    if a.snapshot and good:
        dest = place_snapshot(run, run / "feed" / good[-1]["file"])
        print("snapshot bound for the verdict: %s" % dest)
    if not good:
        print("no frame carried a signal; the guest had no output to give while this was watching")
        return 1
    print("remember: link %sx%s is the HDMI timing the KVM detected, not the guest's desktop mode; "
          "the guest's own number is in %s"
          % (records[-1]["video_width"], records[-1]["video_height"], run / "evidence/WINDOWS/videoctl.txt"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
