"""The deterministic kernel scheduler behind the emulation stubs (plan/0013#the-kernel-scheduler-stubs).

Synthetic fixtures only: a minimal PE32+ with an ISR, a DPC and a system thread, plus stubs bound
through Harness.stub_import at the harness import page. The synthetic ISR queues the DPC, the DPC
sets the KEVENT the thread waits on, and the thread writes its completion marker.
The real-image half (a silent SMC ending deadlock with Tid 412 parked at +0x4c654 on +0x5bc580)
needs the dump-seeded thread context, device extension, driver globals and ring; per the plan's
own clause it moves to plan/0013#emulation-seeded-from-a-dump and this file records that.
"""
import hashlib
import os
import struct
import sys

import pytest

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, RIG)
import emulate
import emulate_sched
import smc_model

TEXT_BASE = 0x140001000
CALL = 0x140001000
SCRATCH = emulate.SCRATCH_BASE
EVENT = SCRATCH + 0x100
DPC = SCRATCH + 0x200
HANDLE = SCRATCH + 0x300
MARKER = SCRATCH + 0x400
ARRAY = SCRATCH + 0x500
INTERVAL = SCRATCH + 0x600
TIMER = SCRATCH + 0x700
DONE_EVENT = SCRATCH + 0x800

STUB_KESET = emulate.IMPORT_BASE + 0x20
STUB_KEINIT = emulate.IMPORT_BASE + 0x30
STUB_KEINITDPC = emulate.IMPORT_BASE + 0x40
STUB_KEINSERTDPC = emulate.IMPORT_BASE + 0x50
STUB_KEWAIT = emulate.IMPORT_BASE + 0x60
STUB_KEWAITMULTI = emulate.IMPORT_BASE + 0x70
STUB_PSCT = emulate.IMPORT_BASE + 0x80
STUB_VPSYNC = emulate.IMPORT_BASE + 0x90
STUB_VPQUEUEDPC = emulate.IMPORT_BASE + 0xA0
STUB_VPCREATEEVENT = emulate.IMPORT_BASE + 0xB0
STUB_VPSETEVENT = emulate.IMPORT_BASE + 0xC0
STUB_VPWAIT = emulate.IMPORT_BASE + 0xD0
STUB_KEDELAY = emulate.IMPORT_BASE + 0xE0
STUB_KEINITTIMER = emulate.IMPORT_BASE + 0xF0
STUB_KESETTIMER = emulate.IMPORT_BASE + 0x100
STUB_VPSTARTTIMER = emulate.IMPORT_BASE + 0x110
EVENT_PTR = SCRATCH + 0x900


def synthetic_pe32plus_with_code(code, file_align=0x200, sect_align=0x1000):
    dos = bytearray(0x80)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x80)
    pe = bytearray(24 + 240)
    pe[0:4] = b"PE\0\0"
    struct.pack_into("<H", pe, 6, 1)
    struct.pack_into("<H", pe, 4 + 16, 240)
    opt = 24
    struct.pack_into("<H", pe, opt, 0x20B)
    struct.pack_into("<Q", pe, opt + 24, 0x140000000)
    struct.pack_into("<I", pe, opt + 32, sect_align)
    struct.pack_into("<I", pe, opt + 36, file_align)
    struct.pack_into("<I", pe, opt + 60, file_align)
    struct.pack_into("<I", pe, opt + 56, sect_align * 2)
    headers = bytearray(file_align)
    headers[0:len(dos)] = dos
    headers[0x80:0x80 + len(pe)] = pe
    h = bytearray(40)
    h[0:6] = b".text\0"
    struct.pack_into("<IIIIII", h, 8, file_align, sect_align, file_align, file_align, 0, 0)
    struct.pack_into("<I", h, 32, 0x60000020)
    raw_len = max(file_align, ((len(code) + file_align - 1) // file_align) * file_align)
    struct.pack_into("<II", h, 8, raw_len, sect_align)
    struct.pack_into("<I", h, 16, raw_len)
    headers[0x80 + 24 + 240:0x80 + 24 + 240 + 40] = h
    return bytes(headers) + code.ljust(raw_len, b"\x90")


def mov_rax(v):
    return b"\x48\xb8" + struct.pack("<Q", v)


def mov_rcx(v):
    return b"\x48\xb9" + struct.pack("<Q", v)


def mov_rdx(v):
    return b"\x48\xba" + struct.pack("<Q", v)


def mov_r8(v):
    return b"\x49\xb8" + struct.pack("<Q", v)


def mov_r9(v):
    return b"\x49\xb9" + struct.pack("<Q", v)


def store_rsp(off, v):
    return mov_rax(v) + b"\x48\x89\x44\x24" + bytes([off])


def store_abs(addr, value):
    return (mov_rax(addr) + mov_rcx(value) +
            b"\x48\x89\x08")


def call(addr):
    return mov_rax(addr) + b"\xff\xd0"


PROLOGUE = b"\x48\x83\xec\x40"          # sub rsp, 0x40
EPILOGUE = b"\x48\x83\xc4\x40\xc3"      # add rsp, 0x40; ret


def build_chain_code():
    main_va = TEXT_BASE + 0x000
    isr_va = TEXT_BASE + 0x100
    dpc_va = TEXT_BASE + 0x200
    thread_va = TEXT_BASE + 0x300
    main = (PROLOGUE +
            # KeInitializeEvent(EVENT, SynchronizationEvent=1, FALSE)
            mov_rcx(EVENT) + mov_rdx(1) + mov_r8(0) + call(STUB_KEINIT) +
            # KeInitializeDpc(DPC, dpc_routine, 0)
            mov_rcx(DPC) + mov_rdx(dpc_va) + mov_r8(0) + call(STUB_KEINITDPC) +
            # PsCreateSystemThread(&HANDLE, 0, 0, 0, 0, thread_routine, 0)
            mov_rcx(HANDLE) + mov_rdx(0) + mov_r8(0) + mov_r9(0) +
            store_rsp(0x20, 0) + store_rsp(0x28, thread_va) + store_rsp(0x30, 0) +
            call(STUB_PSCT) +
            # VideoPortSynchronizeExecution(ext, 0, isr_routine, ctx)
            mov_rcx(0x1111) + mov_rdx(0) + mov_r8(isr_va) + mov_r9(0x2222) +
            call(STUB_VPSYNC) +
            EPILOGUE)
    isr = (PROLOGUE +
           # KeInsertQueueDpc(DPC, 1, 2)
           mov_rcx(DPC) + mov_rdx(1) + mov_r8(2) + call(STUB_KEINSERTDPC) +
           b"\xb8\x01\x00\x00\x00" +      # mov eax, 1 (synchronize routine returns TRUE)
           EPILOGUE)
    dpc = (PROLOGUE +
           # KeSetEvent(EVENT, 0, FALSE)
           mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" + call(STUB_KESET) +
           EPILOGUE)
    thread = (PROLOGUE +
              # KeWaitForSingleObject(EVENT, 0, 0, 0, NULL)
              mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" + b"\x45\x31\xc9" +
              store_rsp(0x20, 0) + call(STUB_KEWAIT) +
              # marker = 0x5a5a
              store_abs(MARKER, 0x5A5A) +
              EPILOGUE)
    code = (main.ljust(0x100, b"\x90") + isr.ljust(0x100, b"\x90") +
            dpc.ljust(0x100, b"\x90") + thread.ljust(0x100, b"\x90"))
    return synthetic_pe32plus_with_code(code), main_va, isr_va, dpc_va, thread_va


def bind_chain_stubs(sched, sched_api):
    for full, addr in (
            ("ntoskrnl.exe!KeInitializeEvent", STUB_KEINIT),
            ("ntoskrnl.exe!KeSetEvent", STUB_KESET),
            ("ntoskrnl.exe!KeWaitForSingleObject", STUB_KEWAIT),
            ("ntoskrnl.exe!KeInsertQueueDpc", STUB_KEINSERTDPC),
            ("ntoskrnl.exe!KeInitializeDpc", STUB_KEINITDPC),
            ("ntoskrnl.exe!PsCreateSystemThread", STUB_PSCT),
            ("VIDEOPRT.SYS!VideoPortSynchronizeExecution", STUB_VPSYNC)):
        sched.bind_stub(full, addr)


def make_chain_scheduler(script=None, seed=None):
    image, main_va, isr_va, dpc_va, thread_va = build_chain_code()
    h = emulate.Harness(image)
    sched = emulate_sched.Scheduler(h, script=script, seed=seed)
    bind_chain_stubs(sched, None)
    h.write_bytes(SCRATCH, bytes(0x1000))
    main = sched.create_context("thread", main_va, name="main", tid=400)
    return h, sched, main


def test_interrupt_to_dpc_to_thread_chain_runs_on_a_synthetic_fixture():
    h, sched, main = make_chain_scheduler(
        script=["main", "Tid 412", "isr", "dpc", "main"])
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    events = [e for e in sched.trace if e[0] == "run"]
    names = [e[1] for e in events]
    assert names[0] == "main"
    assert "ISR 0x%x" % (TEXT_BASE + 0x100) in names
    assert "DPC 0x%x" % (TEXT_BASE + 0x200) in names
    assert "Tid 412" in names
    # the thread parks on the unsignaled event, then wakes from the DPC's KeSetEvent
    parks = [e for e in sched.trace if e[0] == "park" and e[1] == "Tid 412"]
    wakes = [e for e in sched.trace if e[0] == "wake" and e[1] == "Tid 412"]
    assert parks and wakes, sched.trace
    assert parks[0][3] == "0x%x" % EVENT
    assert struct.unpack("<Q", h.uc.mem_read(MARKER, 8))[0] == 0x5A5A
    # main's VideoPortSynchronizeExecution got the ISR's TRUE return value
    assert main.return_value == 1
    # the thread consumed the SynchronizationEvent: SignalState is back to zero
    assert struct.unpack("<I", h.uc.mem_read(EVENT + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0] == 0
    # ISR precedes DPC precedes the thread's marker-writing run
    assert names.index("ISR 0x%x" % (TEXT_BASE + 0x100)) < names.index(
        "DPC 0x%x" % (TEXT_BASE + 0x200))
    assert names.index("DPC 0x%x" % (TEXT_BASE + 0x200)) < len(names) - 1


def test_seeded_order_is_deterministic_and_differs_from_creation_order():
    def run(seed):
        h, sched, main = make_chain_scheduler(seed=seed)
        report = sched.run()
        assert report["status"] == "complete", report["text"]
        return report["interleaving"]
    default = run(None)
    a = run(11)
    b = run(11)
    assert a == b
    assert a != default
    assert len(a) >= 4
    assert a[0] == "main"


def test_event_objects_are_real_kevent_bytes_in_emulated_memory():
    # routine: KeWaitForSingleObject(EVENT, 0, 0, 0, NULL); ret
    main = (PROLOGUE + mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" +
            b"\x45\x31\xc9" + store_rsp(0x20, 0) + call(STUB_KEWAIT) + EPILOGUE)
    h = emulate.Harness(synthetic_pe32plus_with_code(main.ljust(0x200, b"\x90")))
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("ntoskrnl.exe!KeWaitForSingleObject", STUB_KEWAIT)
    # the driver's own KEVENT bytes: Type=SynchronizationEvent(1), SignalState=1
    h.write_bytes(EVENT, struct.pack("<B3xI", 1, 1) + bytes(KEVENT_TAIL))
    ctx = sched.create_context("thread", TEXT_BASE, name="Tid 412")
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    assert ctx.return_value == emulate_sched.STATUS_SUCCESS
    # KeWaitForSingleObject consumed the SynchronizationEvent by writing the KEVENT bytes
    assert struct.unpack("<I", h.uc.mem_read(EVENT + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0] == 0

    # KeSetEvent flips the real bytes to 1 and returns the previous state in rax
    main2 = (PROLOGUE + mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" +
             call(STUB_KESET) + EPILOGUE)
    h2 = emulate.Harness(synthetic_pe32plus_with_code(main2.ljust(0x200, b"\x90")))
    s2 = emulate_sched.Scheduler(h2)
    s2.bind_stub("ntoskrnl.exe!KeSetEvent", STUB_KESET)
    h2.write_bytes(EVENT, struct.pack("<B3xI", 1, 0) + bytes(KEVENT_TAIL))
    c2 = s2.create_context("thread", TEXT_BASE, name="Tid 412")
    rep2 = s2.run()
    assert rep2["status"] == "complete", rep2["text"]
    assert c2.return_value == 0
    assert struct.unpack("<I", h2.uc.mem_read(EVENT + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0] == 1


KEVENT_TAIL = (emulate_sched.KEVENT_SIZE - 8)


def test_deadlock_names_each_context_and_its_wait_object():
    # two threads both wait on the unsignaled event forever
    wait = (PROLOGUE + mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" +
            b"\x45\x31\xc9" + store_rsp(0x20, 0) + call(STUB_KEWAIT) + EPILOGUE)
    h = emulate.Harness(synthetic_pe32plus_with_code(wait.ljust(0x200, b"\x90")))
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("ntoskrnl.exe!KeWaitForSingleObject", STUB_KEWAIT)
    h.write_bytes(EVENT, struct.pack("<B3xI", 1, 0) + bytes(KEVENT_TAIL))
    sched.create_context("thread", TEXT_BASE, name="Tid 412", tid=412)
    sched.create_context("thread", TEXT_BASE, name="Tid 416", tid=416)
    report = sched.run()
    assert report["status"] == "deadlock"
    assert "deadlock" in report["text"]
    assert "Tid 412" in report["text"] and "Tid 416" in report["text"]
    assert "0x%x" % EVENT in report["text"]
    rows = {r["name"]: r for r in report["contexts"]}
    assert rows["Tid 412"]["state"] == "parked"
    assert rows["Tid 416"]["state"] == "parked"
    assert rows["Tid 412"]["wait_object"] == "0x%x" % EVENT
    assert rows["Tid 416"]["wait_object"] == "0x%x" % EVENT


def test_wait_for_multiple_objects_returns_the_signaled_index_and_consumes_it():
    # KeWaitForMultipleObjects(2, ARRAY, WaitAny=1, WaitReason=0, WaitMode=0, Alertable=0,
    #                          Timeout=NULL, WaitBlockArray=NULL)
    # Count=2, Object[]=ARRAY, WaitType=WaitAny(1), WaitReason=0, WaitMode=0(5th),
    # Alertable=0(6th), Timeout=NULL(7th), WaitBlockArray=NULL(8th)
    main = (PROLOGUE + mov_rcx(2) + mov_rdx(ARRAY) + mov_r8(1) +
            b"\x45\x31\xc9" + store_rsp(0x20, 0) + store_rsp(0x28, 0) +
            store_rsp(0x30, 0) + store_rsp(0x38, 0) +
            call(STUB_KEWAITMULTI) + EPILOGUE)
    h = emulate.Harness(synthetic_pe32plus_with_code(main.ljust(0x200, b"\x90")))
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("ntoskrnl.exe!KeWaitForMultipleObjects", STUB_KEWAITMULTI)
    h.write_bytes(EVENT, struct.pack("<B3xI", 1, 0) + bytes(KEVENT_TAIL))
    h.write_bytes(DONE_EVENT, struct.pack("<B3xI", 1, 1) + bytes(KEVENT_TAIL))
    h.write_bytes(ARRAY, struct.pack("<QQ", EVENT, DONE_EVENT))
    ctx = sched.create_context("thread", TEXT_BASE, name="Tid 412")
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    assert ctx.return_value == 1
    assert struct.unpack("<I", h.uc.mem_read(DONE_EVENT + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0] == 0
    assert struct.unpack("<I", h.uc.mem_read(EVENT + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0] == 0


def test_timer_fires_its_dpc_after_virtual_ticks_and_wakes_a_waiting_thread():
    # main: KeInitializeTimer(TIMER); KeSetTimer(TIMER, -10000, DPC); KeWaitForSingleObject(EVENT)
    # DPC: KeSetEvent(EVENT, 0, 0); ret
    main_va = TEXT_BASE
    dpc_va = TEXT_BASE + 0x100
    main = (PROLOGUE +
            mov_rcx(TIMER) + call(STUB_KEINITTIMER) +
            mov_rcx(DPC) + mov_rdx(dpc_va) + mov_r8(0) + call(STUB_KEINITDPC) +
            mov_rcx(TIMER) + mov_rdx(0xFFFFFFFFFFFFD8F0) + mov_r8(DPC) +
            call(STUB_KESETTIMER) +
            mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" + b"\x45\x31\xc9" +
            store_rsp(0x20, 0) + call(STUB_KEWAIT) + EPILOGUE)
    dpc = (PROLOGUE + mov_rcx(EVENT) + b"\x31\xd2" + b"\x45\x31\xc0" +
           call(STUB_KESET) + EPILOGUE)
    image = synthetic_pe32plus_with_code(
        main.ljust(0x100, b"\x90") + dpc.ljust(0x100, b"\x90"))
    h = emulate.Harness(image)
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("ntoskrnl.exe!KeInitializeTimer", STUB_KEINITTIMER)
    sched.bind_stub("ntoskrnl.exe!KeInitializeDpc", STUB_KEINITDPC)
    sched.bind_stub("ntoskrnl.exe!KeSetTimer", STUB_KESETTIMER)
    sched.bind_stub("ntoskrnl.exe!KeSetEvent", STUB_KESET)
    sched.bind_stub("ntoskrnl.exe!KeWaitForSingleObject", STUB_KEWAIT)
    h.write_bytes(SCRATCH, bytes(0x1000))
    h.write_bytes(DPC, bytes(0x40))
    h.write_bytes(EVENT, struct.pack("<B3xI", 1, 0) + bytes(KEVENT_TAIL))
    ctx = sched.create_context("thread", main_va, name="Tid 412")
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    assert report["tick"] >= 1
    assert ctx.return_value == 0
    assert any(e[0] == "timer_fire" for e in sched.trace)
    assert any(e[0] == "queue_dpc" for e in sched.trace)
    assert any(e[0] == "park" and e[1] == "Tid 412" for e in sched.trace)


def test_delay_execution_parks_and_advances_the_virtual_tick():
    main = (PROLOGUE + mov_rcx(0) + mov_rdx(0) + mov_r8(INTERVAL) +
            call(STUB_KEDELAY) + EPILOGUE)
    h = emulate.Harness(synthetic_pe32plus_with_code(main.ljust(0x200, b"\x90")))
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("ntoskrnl.exe!KeDelayExecutionThread", STUB_KEDELAY)
    h.write_bytes(INTERVAL, struct.pack("<q", -20000))
    ctx = sched.create_context("thread", TEXT_BASE, name="Tid 412")
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    assert report["tick"] == 2
    assert ctx.return_value == 0
    assert any(e[0] == "park" and e[2] == "delay" for e in sched.trace)



def test_videoport_event_stubs_create_signal_and_wait_on_real_kevent_bytes():
    # VideoPortCreateEvent(ext=0, SynchronizationEvent flag=0, 0, &EVENT_PTR);
    # VideoPortSetEvent(ext=0, event); VideoPortWaitForSingleObject(ext=0, event, NULL); ret
    main = (PROLOGUE +
            mov_rcx(0) + b"\x31\xd2" + mov_r8(0) + mov_r9(EVENT_PTR) +
            call(STUB_VPCREATEEVENT) +
            mov_rax(EVENT_PTR) + b"\x48\x8b\x10" +      # mov rdx, [rax] (event ptr)
            b"\x31\xc9" + call(STUB_VPSETEVENT) +
            mov_rax(EVENT_PTR) + b"\x48\x8b\x10" +
            b"\x31\xc9" + b"\x45\x31\xc0" + call(STUB_VPWAIT) + EPILOGUE)
    h = emulate.Harness(synthetic_pe32plus_with_code(main.ljust(0x200, b"\x90")))
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("VIDEOPRT.SYS!VideoPortCreateEvent", STUB_VPCREATEEVENT)
    sched.bind_stub("VIDEOPRT.SYS!VideoPortSetEvent", STUB_VPSETEVENT)
    sched.bind_stub("VIDEOPRT.SYS!VideoPortWaitForSingleObject", STUB_VPWAIT)
    h.write_bytes(SCRATCH, bytes(0x1000))
    ctx = sched.create_context("thread", TEXT_BASE, name="Tid 412")
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    assert ctx.return_value == 0
    event_addr = struct.unpack("<Q", h.uc.mem_read(EVENT_PTR, 8))[0]
    assert event_addr != 0
    # SynchronizationEvent Type byte is 1; synchronous wait consumed the signaled state
    assert h.uc.mem_read(event_addr + emulate_sched.KEVENT_TYPE, 1)[0] == 1
    assert struct.unpack("<I", h.uc.mem_read(event_addr + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0] == 0
    assert any(e[0] == "create_event" for e in sched.trace)
    assert any(e[0] == "set" for e in sched.trace)


def test_videoport_create_event_flags_encode_type_and_initial_state():
    # three calls with flags 0 (sync, unsignaled), 1 (notification), 2 (sync + initial signaled)
    out_ptrs = (EVENT_PTR, EVENT_PTR + 0x10, EVENT_PTR + 0x20)
    main = PROLOGUE
    for flag, ptr in zip((0, 1, 2), out_ptrs):
        main += (mov_rcx(0) + mov_rdx(flag) + mov_r8(0) + mov_r9(ptr) +
                 call(STUB_VPCREATEEVENT))
    main += EPILOGUE
    h = emulate.Harness(synthetic_pe32plus_with_code(main.ljust(0x200, b"\x90")))
    sched = emulate_sched.Scheduler(h)
    sched.bind_stub("VIDEOPRT.SYS!VideoPortCreateEvent", STUB_VPCREATEEVENT)
    h.write_bytes(SCRATCH, bytes(0x1000))
    sched.create_context("thread", TEXT_BASE, name="Tid 412")
    report = sched.run()
    assert report["status"] == "complete", report["text"]
    types, signals = [], []
    for ptr in out_ptrs:
        addr = struct.unpack("<Q", h.uc.mem_read(ptr, 8))[0]
        types.append(h.uc.mem_read(addr + emulate_sched.KEVENT_TYPE, 1)[0])
        signals.append(struct.unpack(
            "<I", h.uc.mem_read(addr + emulate_sched.KEVENT_SIGNAL_STATE, 4))[0])
    assert types == [1, 0, 1]
    assert signals == [0, 0, 1]


def test_bind_imports_binds_the_real_images_kernel_and_videoport_stubs():
    combined = os.path.join(RIG, "work", "rea", "combined-ati2mtag.sys")
    if not os.path.exists(combined):
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 f6f2e6866892...) is absent; "
                    "real driver images are not committed")
    image = open(combined, "rb").read()
    assert hashlib.sha256(image).hexdigest() == \
        "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
    h = emulate.Harness(image)
    sched = emulate_sched.Scheduler(h)
    bound = sched.bind_imports()
    for api in ("KeInitializeEvent", "KeSetEvent", "KeClearEvent", "KeInsertQueueDpc",
                "KeInitializeTimer", "KeSetTimer", "KeSetTimerEx", "KeWaitForMultipleObjects",
                "KeWaitForSingleObject", "PsCreateSystemThread", "KeDelayExecutionThread",
                "VideoPortSynchronizeExecution"):
        assert api in bound, api
        assert bound[api] in h.func_stubs
    # this image does not import these VideoPort equivalents; bind_imports does not invent them
    assert "VideoPortQueueDpc" not in bound
    assert "VideoPortCreateEvent" not in bound

def test_real_image_half_is_deferred_to_the_dump_seeded_task():
    # The plan allows this half to move to the next task when the XPDM roots lack the dump's
    # thread contexts. The combined image is pinned when present; the deferral is explicit.
    combined = os.path.join(RIG, "work", "rea", "combined-ati2mtag.sys")
    if not os.path.exists(combined):
        pytest.skip("work/rea/combined-ati2mtag.sys (sha256 f6f2e6866892...) is absent; "
                    "real driver images are not committed")
    image = open(combined, "rb").read()
    digest = hashlib.sha256(image).hexdigest()
    assert digest == "f6f2e68668927610a116ebd912b633e57b7a24fb8894de48ac4324218804b666"
    note = emulate_sched.REAL_IMAGE_NOTE
    assert "emulation-seeded-from-a-dump" in note
    assert "+0x4c654" in note and "+0x5bc580" in note and "Tid 412" in note
    # A fresh run of the map's system-thread root (+0x43cf0) with the SMC running-carried and
    # silent does not reach the dump's deadlock on +0x5bc580: without the dump's thread context,
    # device extension, globals and ring it cannot reach the +0x4c654 wait. This is why the
    # real-image half moves to the dump-seeded task.
    h = emulate.Harness(image, smc_bus=smc_model.SMCModel(state="running-carried",
                                                         policy="silent"))
    h.bind_imports()
    try:
        result = h.call_function(0x10000 + 0x43cf0, rcx=emulate.SCRATCH_BASE,
                                 instruction_cap=20000)
        reason = result["reason"]
    except emulate.EmulationError:
        reason = "error"
    assert reason in ("capped", "error"), reason
