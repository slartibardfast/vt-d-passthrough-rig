"""The KD client dispatches a command while the target is quiet.

Measured on the debug-arm boot of 2026-12-14: `poll_cmd` ran only between received packets, so a
`break` or `read` placed in `cmd` against a silent target was never picked up (the working captures
only ever issued commands mid-storm). The client now carries an independent poller; this test holds
it: with no packets arriving, a command is dispatched within a second.
"""
import importlib.util
import os
import sys
import time
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent


def load():
    spec = importlib.util.spec_from_file_location("kdc", RIG / "kdc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SilentSocket:
    """A socket that never delivers packets and records what is sent."""

    def __init__(self):
        self.sent = []

    def sendall(self, data):
        self.sent.append(bytes(data))


class QuietKd:
    def __init__(self):
        self.s = SilentSocket()
        self.my_pid = 0x80800001
        self.pending = None

    def send_data(self, ptype, data, pid=None):
        self.s.sent.append((ptype, bytes(data), pid))

    def send_control(self, ptype, pid):
        self.s.sent.append((ptype, b"", pid))


def test_a_command_dispatches_while_no_packet_arrives(tmp_path, monkeypatch):
    kdc = load()
    monkeypatch.setattr(kdc, "RIG", str(tmp_path))
    kd = QuietKd()
    stop = kdc.start_cmd_poller(kd, interval=0.05)
    try:
        (tmp_path / "cmd").write_text("break\n")
        deadline = time.time() + 1.5
        while time.time() < deadline and not kd.s.sent:
            time.sleep(0.02)
    finally:
        stop.set()
    assert kd.s.sent, "a break placed in cmd was not sent while the target was silent"
    assert kdc.BREAKIN == kd.s.sent[0]
    assert not (tmp_path / "cmd").exists(), "the one-shot command file must be consumed"


class RecordKd(QuietKd):
    def __init__(self):
        super().__init__()
        self.sent_pids = []

    def send_data(self, ptype, data, pid=None):
        self.sent_pids.append(pid)
        self.sent.append((ptype, bytes(data), pid))


def test_a_manipulate_uses_the_target_last_seen_id(tmp_path, monkeypatch):
    """The KD wire expects the debugger's packet to carry the target's last-seen id;
    a static id leaves ReadMemory unanswered (measured on the 2026-12-14 debug boot)."""
    kdc = load()
    monkeypatch.setattr(kdc, "RIG", str(tmp_path))
    kd = RecordKd()
    kd.send_data = lambda ptype, data, pid=None: kd.sent_pids.append(pid)
    kdc.note_target_pid(kd, 0x80800000)          # the target's last packet id
    kdc._dispatch_cmd(kd, "read fffffadfab470580 20")
    assert kd.sent_pids == [0x80800000]


def test_the_execution_breakpoint_enables_only_dr0():
    """DR7 L0=1 with RW0=00 (execute) and LEN0=00 (one byte) is exactly 1."""
    kdc = load()
    assert kdc.dr7_enable_exec() == 1


def test_a_hwbreak_command_records_the_address_and_asks_for_the_context(tmp_path, monkeypatch):
    kdc = load()
    monkeypatch.setattr(kdc, "RIG", str(tmp_path))
    kd = QuietKd()
    kdc._dispatch_cmd(kd, "hwbreak 0x12bc1e")
    assert kd.hw_addr == 0x12BC1E
    assert kd.pending == "hwbreak-set"
    assert kd.s.sent, "the GetContext request must be sent"


def test_the_descriptor_parses_as_count_load_size_source():
    """The uploader reads [RDX]=count, [RDX+8]=load address, [RDX+0xC]=size, [RDX+0x10]=source."""
    import struct
    kdc = load()
    blob = struct.pack("<IIIIQ", 1, 0, 0x20000, 0x1FDEC, 0x32C120)
    assert kdc.descriptor_fields(blob) == {"count": 1, "load": 0x20000,
                                           "size": 0x1FDEC, "source": 0x32C120}
