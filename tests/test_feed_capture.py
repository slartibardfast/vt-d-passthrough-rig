"""The feed capture tool's rules, tested without a browser or a guest.

A photographed frame is evidence only if a reader can tell a live session from a held picture, and
only if the link number is not mistaken for the guest's mode. Those two rules are the whole reason
the tool exists, so they are the things pinned here.
"""
import base64
import http.server
import importlib.util
import io
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import pytest

RIG = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("feed_capture", (RIG / "feed-capture.py").as_posix())
fc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fc)

LIVE = {"w": 1280, "h": 1024, "rs": 4, "paused": False, "t": 14.6, "text": "Session"}
NO_SIGNAL = {"w": 0, "h": 0, "rs": 0, "paused": True, "t": 0.0, "text": "No HDMI signal detected"}


def test_a_record_carries_the_pair_that_separates_a_stream_from_a_held_picture():
    rec = fc.sidecar("feed-000000.png", "2026-11-17T22:55:00Z", LIVE)
    assert rec["paused"] is False, "paused is half of the liveness evidence"
    assert rec["current_time"] == 14.6, "currentTime is the other half"
    assert rec["captured_utc"].endswith("Z"), "the distance between two frames has to be readable"
    assert rec["signal"] is True


def test_the_kvm_no_signal_card_is_not_counted_as_output():
    rec = fc.sidecar("feed-000001.png", "2026-11-17T22:55:20Z", NO_SIGNAL)
    assert rec["signal"] is False, "the KVM's own card is not the guest's desktop"
    assert not fc.has_signal(NO_SIGNAL)
    assert fc.has_signal(LIVE)


def test_a_stream_that_reports_pixels_but_is_paused_is_not_signal():
    frozen = dict(LIVE, paused=True)
    assert not fc.has_signal(frozen), ("a paused element with a full timing is exactly a held "
                                       "frame, which is the failure this tool has to name")


def test_the_link_timing_is_recorded_and_named_as_the_link():
    rec = fc.sidecar("feed-000002.png", "2026-11-17T22:55:40Z", LIVE)
    assert rec["video_width"] == 1280 and rec["video_height"] == 1024
    assert "width" not in rec and "height" not in rec, ("a bare `width` here would be read as the "
                                                        "guest's mode, which is the mistake on record")
    text = (RIG / "feed-capture.py").read_text()
    assert "not the guest's desktop mode" in text, ("the tool has to say out loud what the number "
                                                   "is not, because a bare 1280x1024 reads as a mode")


def test_the_snapshot_lands_where_the_verdict_producer_looks(tmp_path):
    frame = tmp_path / "feed" / "feed-225500.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"\x89PNG fake")
    dest = fc.place_snapshot(tmp_path, frame)
    assert dest.parent == tmp_path, "desktop-evidence.py globs the run top level, not feed/"
    assert dest.read_bytes() == b"\x89PNG fake"


def test_the_binding_runs_from_the_ledger_alone_when_the_hold_ends_first(tmp_path):
    """The launcher stops the capture when the guest leaves, and the frame it took is still evidence."""
    run = tmp_path / "run"
    (run / "feed").mkdir(parents=True)
    records = [{"file": "feed-000001.png", "signal": False}, {"file": "feed-000002.png", "signal": True}]
    (run / "feed" / "feed.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (run / "feed" / "feed-000001.png").write_bytes(b"card")
    (run / "feed" / "feed-000002.png").write_bytes(b"desktop")
    got = subprocess.run([sys.executable, str(RIG / "feed-capture.py"), str(run), "--bind-snapshot"],
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    assert (run / "snapshot-feed-000002.png").read_bytes() == b"desktop", \
        "the frame carrying signal is the one bound, not the newest file"


def test_a_ledger_with_no_signal_frame_binds_nothing_and_says_so(tmp_path):
    run = tmp_path / "run"
    (run / "feed").mkdir(parents=True)
    (run / "feed" / "feed.jsonl").write_text(json.dumps({"file": "feed-000001.png", "signal": False}) + "\n")
    (run / "feed" / "feed-000001.png").write_bytes(b"card")
    got = subprocess.run([sys.executable, str(RIG / "feed-capture.py"), str(run), "--bind-snapshot"],
                         capture_output=True, text=True)
    assert got.returncode == 3, got.stdout + got.stderr
    assert "no frame carrying signal" in got.stderr, "the reader is told nothing was bound, and why"
    assert not list(run.glob("snapshot-*.png")), "a no-signal card is never promoted to a snapshot"


def test_the_login_is_reused_rather_than_restated():
    src = (RIG / "feed-capture.py").read_text()
    assert "glkvm-eyes.py" in src, "the login and its error meanings live in one file"
    assert "api/auth/login" not in src, "so the endpoint must not appear twice in the rig"


def test_the_capture_photographs_the_whole_window_unless_it_is_only_waiting_for_signal():
    """A hold needs frames from its end, and the old rule stopped after its first minute.

    The stop condition is a function rather than a line inside the loop so that the rule, which is the
    thing that was wrong, is the thing a test can reach without a browser and a live feed.
    """
    assert fc.keeps_going(0, 600, 99, 0), "a default capture keeps going long past three frames"
    assert not fc.keeps_going(0, 600, 3, 3), "a caller that is only waiting for the card stops when it wakes"
    assert not fc.keeps_going(600, 600, 0, 0), "the window still bounds the capture"
    assert fc.keeps_going(599, 600, 0, 3), "waiting for signal does not end the window early"


def test_the_launcher_leaves_the_whole_window_to_the_hold():
    """The launcher photographs during a hold, so it must not ask for the wait-for-signal rule."""
    src = (RIG / "run-experiment.sh").read_text()
    assert "--until-signal" not in src, \
        "the launcher asked feed-capture to stop early, which leaves the held session unphotographed"
    assert "feed-capture.py" in src and "--snapshot" in src


def test_an_idle_link_is_photographed_quickly_while_the_card_may_wake_and_slowly_after():
    """The window a console reading is judged on is the guest's first ten seconds, so frames have to be
    two seconds apart there. Both boots of 2026-12-08 were first photographed about 40 s in."""
    assert fc.gap(False, 0) == 2 and fc.gap(False, 119) == 2
    assert fc.gap(False, 120) == 25, "an idle link after the window is photographed as rarely as before"
    assert fc.gap(True, 0) == 20 and fc.gap(True, 900) == 20, "a live link keeps the hold's cadence"


def test_the_capture_says_when_it_is_armed_and_the_time_is_the_one_the_record_carries(tmp_path):
    ready = tmp_path / "run" / "feed" / "ready"
    when = fc.arm(ready)
    assert ready.is_file() and when == ready.read_text().strip() and when.endswith("Z")


def test_the_audit_says_whether_the_first_frame_preceded_the_guest(tmp_path):
    run = tmp_path / "run"
    (run / "feed").mkdir(parents=True)
    rows = [{"file": "feed-000000.png", "captured_utc": "2026-12-08T16:30:00Z", "signal": False},
            {"file": "feed-000002.png", "captured_utc": "2026-12-08T16:30:12Z", "signal": True}]
    (run / "feed" / "feed.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    audit = [sys.executable, str(RIG / "feed-capture.py"), str(run), "--audit"]

    (run / "run.json").write_text(json.dumps({"started": "2026-12-08T16:30:05Z",
                                               "feed_started": "2026-12-08T16:29:59Z"}))
    got = subprocess.run(audit, capture_output=True, text=True)
    assert got.returncode == 0, got.stdout + got.stderr
    assert "first frame 2026-12-08T16:30:00Z" in got.stdout
    assert "first frame with signal 2026-12-08T16:30:12Z" in got.stdout
    assert "feed armed 2026-12-08T16:29:59Z; guest started 2026-12-08T16:30:05Z" in got.stdout

    (run / "run.json").write_text(json.dumps({"started": "2026-12-08T16:29:50Z"}))
    got = subprocess.run(audit, capture_output=True, text=True)
    assert got.returncode == 1, "a first frame after the guest started is named, not passed"
    assert "feed armed not recorded" in got.stdout, "a run that never armed says so"

    (run / "run.json").write_text(json.dumps({"outcome": "booting"}))
    got = subprocess.run(audit, capture_output=True, text=True)
    assert got.returncode == 2, "no start time, no claim"


PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(40))  # not a picture: only the bytes travelling whole is checked


class FakePage:
    """Answers the two expressions the capture asks a page: the stream's state, and its pixels."""

    def __init__(self, state, value):
        self.state, self.value, self.shots = state, value, []

    def ev(self, expr, await_promise=False):
        return {"result": {"value": json.dumps(self.state) if expr == fc.STATE else self.value}}

    def shot(self, path):
        Path(path).write_bytes(b"the page")
        self.shots.append(Path(path).name)


def test_the_native_frame_is_written_byte_for_byte_and_named():
    """On 2026-12-08 the frames were 444 by 355 photographs of a 1280 by 1024 link: layout, and no finer."""
    url = "data:image/png;base64," + base64.b64encode(PNG).decode()
    with tempfile.TemporaryDirectory() as tmp:
        assert fc.native(FakePage(LIVE, url), Path(tmp) / "frame-000000.png") == "frame-000000.png"
        assert (Path(tmp) / "frame-000000.png").read_bytes() == PNG
        for given in (None, "data:,", {"pixels": "not a data URL"}, ""):
            assert fc.native(FakePage(LIVE, given), Path(tmp) / "frame-000001.png") is None, given
        assert not (Path(tmp) / "frame-000001.png").exists(), "a frame that was not given is not a file"


def test_every_photograph_that_carries_signal_gets_its_copy_at_the_link_s_size(tmp_path, monkeypatch):
    url = "data:image/png;base64," + base64.b64encode(PNG).decode()
    now = [0.0]
    monkeypatch.setattr(fc.time, "time", lambda: now[0])
    monkeypatch.setattr(fc.time, "sleep", lambda s: now.__setitem__(0, now[0] + max(s, 1)))

    def quiet(*_):
        pass

    page = FakePage(LIVE, url)
    out = tmp_path / "feed"
    records = fc.capture(page, out, 25, log=quiet)
    assert len(records) == 2 and page.shots == [r["file"] for r in records]
    for rec in records:
        assert rec["native"] == rec["file"].replace("feed-", "frame-", 1), "the ledger names the copy"
        assert (out / rec["native"]).read_bytes() == PNG, "and the copy is the stream's own bytes"
    idle = FakePage(NO_SIGNAL, None)
    records = fc.capture(idle, tmp_path / "idle", 3, log=quiet)
    assert records and all(r["native"] is None for r in records), "the KVM's no-signal card has no pixels to keep"
    assert not list((tmp_path / "idle").glob("frame-*.png"))


def test_the_page_is_asked_for_the_pixels_of_the_video_and_nothing_else():
    """The copy is drawn from the <video> element at its own size, not read off the page around it."""
    assert "document.querySelector('video')" in fc.NATIVE
    assert "c.width=v.videoWidth;c.height=v.videoHeight" in fc.NATIVE
    assert "drawImage(v,0,0)" in fc.NATIVE and "toDataURL('image/png')" in fc.NATIVE
    assert "if(!v||!v.videoWidth||!v.videoHeight) return null" in fc.NATIVE, \
        "a stream with no size gives no copy instead of an exception on the page"


PAGE = """<!doctype html><html><body style="margin:0"><video autoplay muted playsinline></video>
<script>
const w=64,h=48,c=document.createElement('canvas');c.width=w;c.height=h;const x=c.getContext('2d');
function draw(){x.fillStyle='#000000';x.fillRect(0,0,w,h);x.fillStyle='#ff0000';x.fillRect(0,0,w/2,h/2);
x.fillStyle='#0000ff';x.fillRect(w/2,h/2,w/2,h/2);x.fillStyle='#ffffff';x.fillRect(w-1,0,1,1);
requestAnimationFrame(draw);}
draw();
const v=document.querySelector('video');v.srcObject=c.captureStream(10);
</script></body></html>"""


def test_a_real_browser_hands_over_the_stream_s_own_pixels(tmp_path):
    """The expression is JavaScript, and nothing but a browser can say whether it runs.

    Runs only where the bridge's `websocket`, a Chromium and `PIL` are installed, which on this
    machine is /usr/bin/python3's packages. No KVM and no card are touched: the page draws a 64 by
    48 pattern and feeds it to a <video> through captureStream, the kind of stream the KVM's page
    plays, and the copy written must carry the pattern's pixels at 64 by 48. The browser is started
    with the launcher's own flags on a port of its own, away from the one the launcher uses.
    """
    pytest.importorskip("websocket")
    image = pytest.importorskip("PIL.Image")
    chromium = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium:
        pytest.skip("no Chromium on this machine")

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    def free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    debug = free_port()
    browser = subprocess.Popen(
        [chromium, "--headless=new", "--remote-debugging-port=%d" % debug, "--user-data-dir=" + str(tmp_path),
         "--no-sandbox", "--disable-gpu", "--autoplay-policy=no-user-gesture-required", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    bridge_spec = importlib.util.spec_from_file_location("cdp", RIG / "cdp.py")
    bridge = importlib.util.module_from_spec(bridge_spec)
    bridge_spec.loader.exec_module(bridge)
    bridge.PORT = debug
    try:
        for _ in range(80):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/json/version" % debug, timeout=1).read()
                break
            except OSError:
                time.sleep(0.25)
        c = bridge.Cdp(bridge.get_ws_url())
        c.nav("http://127.0.0.1:%d/" % server.server_address[1])
        out = tmp_path / "frame.png"
        began = time.time()
        while time.time() - began < 20:
            if fc.native(c, out):
                break
            time.sleep(0.25)
        assert fc.native(c, out) == "frame.png", "the page never gave a copy of its stream"
        got = image.open(io.BytesIO(out.read_bytes()))
        assert got.size == (64, 48), "the copy is the stream's size, not the page's"
        px = got.convert("RGB").load()
        assert px[2, 2] == (255, 0, 0) and px[61, 45] == (0, 0, 255) and px[63, 0] == (255, 255, 255), \
            "the copy carries the pixels the stream carries"
    finally:
        browser.terminate()
        try:
            browser.wait(timeout=10)
        except subprocess.TimeoutExpired:
            browser.kill()
        server.shutdown()
