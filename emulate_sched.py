#!/usr/bin/env python3
"""emulate_sched.py - a deterministic kernel scheduler behind the emulation stubs.

plan/0013#the-kernel-scheduler-stubs. The XPDM miniport synchronises across interrupt, DPC and
system-thread contexts with kernel and VideoPort services. This module binds those imports
through Harness.stub_import to a deterministic scheduler:

  * every thread, DPC and ISR is a Context with its own emulated stack and saved register
    context (one Unicorn engine, context_save/context_restore between slices);
  * an event is a KEVENT in emulated memory: KeInitializeEvent/KeSetEvent/KeResetEvent/
    KeClearEvent read and write Header.SignalState at KEVENT_SIGNAL_STATE (+0x4, the x64
    DISPATCHER_HEADER layout: Type +0, SignalState +4, WaitListHead +8), so the driver's own
    event initialization is what the scheduler observes;
  * a wait parks the current context on its wait object; a set event or a completed ISR wakes
    the appropriate parked waiters; a queued DPC is a runnable context;
  * the scheduler picks the next runnable context from creation order, from a seeded random
    choice (seed=), or from an explicit script (script=["isr", "dpc", "thread", ...]);
  * a run ends `deadlock` when every live context is parked with no timer/wake pending; the
    report names each context and its wait object(s). Timer and delay waits advance a
    deterministic virtual millisecond tick when nothing else is runnable.

The interrupt to DPC to thread chain mirrors the XPDM run contexts the entry-point map names:
HwInterrupt / a VideoPortSynchronizeExecution routine is an ISR (DIRQL), HwTimer / a queued
KDPC or VideoPort DPC runs at DISPATCH_LEVEL, and a PsCreateSystemThread start routine is a
PASSIVE_LEVEL system thread. Nothing here runs on the card.
"""
import random
import struct

import unicorn
import unicorn.x86_const as xc

import emulate

# KEVENT on x64 XP/2003: DISPATCHER_HEADER { UCHAR Type; UCHAR Absolute; UCHAR Size;
# UCHAR Inserted; LONG SignalState; LIST_ENTRY WaitListHead; }. Type 0 = NotificationEvent,
# Type 1 = SynchronizationEvent. The driver's KeInitializeEvent writes the same bytes.
KEVENT_TYPE = 0
KEVENT_SIGNAL_STATE = 4
KEVENT_SIZE = 0x18

NOTIFICATION_EVENT = 0
SYNCHRONIZATION_EVENT = 1
# video.h VideoPortCreateEvent EventFlag bits: low bit selects KEVENT Type (0 = SynchronizationEvent
# in video.h's mask encoding, 1 = NotificationEvent); bit 1 says initial state is signaled.
EVENT_TYPE_MASK = 1
INITIAL_EVENT_STATE_MASK = 2
INITIAL_EVENT_SIGNALED = 2
STATUS_SUCCESS = 0
STATUS_TIMEOUT = 0x102

SCHED_BASE = 0x7FF400000000
SCHED_SIZE = 0x800000
SCHED_STACK_SLOT = 0x20000
SCHED_STACK_POOL = 0x200000       # 16 stacks of 128 KiB
SCHED_HEAP_BASE = SCHED_BASE + SCHED_STACK_POOL

# The real-image half of plan/0013#the-kernel-scheduler-stubs (a silent SMC leaving Tid 412
# parked at +0x4c654 on the KEVENT at +0x5bc580) needs the hung guest's thread context, device
# extension, driver globals and ring, which the dump carries. Starting from the XPDM roots with
# only the image cannot reach that wait; per the plan's own clause the check moves to
# plan/0013#emulation-seeded-from-a-dump.
REAL_IMAGE_NOTE = (
    "the real-image silent-SMC deadlock check (Tid 412 parked at +0x4c654 on the KEVENT at "
    "+0x5bc580) moves to plan/0013#emulation-seeded-from-a-dump: without the dump the XPDM "
    "roots carry no management-thread context, device extension, driver globals or ring")

SCHEDULED_APIS = (
    "KeInitializeEvent", "KeSetEvent", "KeResetEvent", "KeClearEvent",
    "KeWaitForSingleObject", "KeWaitForMultipleObjects",
    "KeInitializeDpc", "KeInsertQueueDpc",
    "KeInitializeTimer", "KeInitializeTimerEx", "KeSetTimer", "KeSetTimerEx",
    "PsCreateSystemThread", "KeDelayExecutionThread",
    "VideoPortQueueDpc", "VideoPortStartTimer", "VideoPortCreateEvent",
    "VideoPortSetEvent", "VideoPortWaitForSingleObject",
    "VideoPortSynchronizeExecution",
)


class SchedulerError(Exception):
    pass


class Context:
    def __init__(self, kind, name, entry, tid=None):
        self.kind = kind              # "thread", "dpc" or "isr"
        self.name = name
        self.entry = entry
        self.tid = tid
        self.state = "runnable"
        self.uc_ctx = None
        self.rip = entry
        self.wait = None              # {"kind": ..., "object": ...}
        self.wait_rip = None
        self.return_value = 0
        self.resume_rax = None
        self.dpc_addr = None
        self.sync_event = None
        self.stack_base = None
        self.stack_top = None
        self.stop_at = set()
        self.stopped_at = None

    def wait_object_label(self):
        if not self.wait:
            return None
        if self.wait.get("objects"):
            return ",".join("0x%x" % o for o in self.wait["objects"])
        if self.wait.get("object") is not None:
            return "0x%x" % self.wait["object"]
        if self.wait.get("kind") == "delay":
            return "tick:%d" % self.wait["wake_tick"]
        return None

    def snapshot(self, base=None):
        out = {
            "kind": self.kind, "name": self.name, "state": self.state,
            "entry": "0x%x" % self.entry, "rip": "0x%x" % self.rip,
            "wait_kind": self.wait["kind"] if self.wait else None,
            "wait_object": self.wait_object_label(),
            "tid": self.tid,
        }
        if self.stopped_at is not None:
            out["stopped_at"] = "0x%x" % self.stopped_at
        if self.wait_rip is not None:
            out["wait_rip"] = "0x%x" % self.wait_rip
            if base is not None:
                out["wait_rip_offset"] = "+0x%x" % (self.wait_rip - base)
                out["rip_offset"] = "+0x%x" % (self.rip - base)
        return out


class Scheduler:
    def __init__(self, harness, seed=None, script=None, tid_base=412, hw_timer=None):
        self.h = harness
        self.uc = harness.uc
        self.seed = seed
        self.rng = random.Random(seed) if seed is not None else None
        self.script = list(script) if script is not None else []
        self.next_tid = tid_base
        self.hw_timer = hw_timer
        self.contexts = []
        self.current = None
        self.tick = 0
        self.trace = []
        self.status = None
        self.bound = {}
        self.dpcs = {}
        self.timers = {}              # timer address -> metadata
        self.timer_queue = []         # scheduled timer entries
        self.sync_results = {}        # internal event address -> ISR return value
        self._stack_slot = 0
        self._heap_next = SCHED_HEAP_BASE
        self._handlers = {}
        for api in SCHEDULED_APIS:
            self._handlers[api] = getattr(self, "_api_" + api)
        self.uc.mem_map(SCHED_BASE, SCHED_SIZE)

    # -- memory helpers -----------------------------------------------------
    def _read_u8(self, va):
        return self.uc.mem_read(va, 1)[0]

    def _read_u32(self, va):
        return struct.unpack("<I", self.uc.mem_read(va, 4))[0]

    def _write_u32(self, va, value):
        self.uc.mem_write(va, struct.pack("<I", value & 0xFFFFFFFF))

    def _read_u64(self, va):
        return struct.unpack("<Q", self.uc.mem_read(va, 8))[0]

    def _write_u64(self, va, value):
        self.uc.mem_write(va, struct.pack("<Q", value & 0xFFFFFFFFFFFFFFFF))

    def _alloc(self, size, align=0x10):
        self._heap_next = (self._heap_next + align - 1) & ~(align - 1)
        addr = self._heap_next
        self._heap_next += size
        if self._heap_next > SCHED_BASE + SCHED_SIZE:
            raise SchedulerError("scheduler heap exhausted")
        self.uc.mem_write(addr, bytes(size))
        return addr

    # -- event bytes --------------------------------------------------------
    def _event_type(self, addr):
        return self._read_u8(addr + KEVENT_TYPE)

    def _event_signal(self, addr):
        return self._read_u32(addr + KEVENT_SIGNAL_STATE)

    def _set_event_signal(self, addr, value):
        self._write_u32(addr + KEVENT_SIGNAL_STATE, value)

    def _init_event(self, addr, event_type, state):
        self.uc.mem_write(addr, bytes(KEVENT_SIZE))
        self.uc.mem_write(addr + KEVENT_TYPE, bytes([event_type & 0xFF]))
        self._set_event_signal(addr, 1 if state else 0)

    def _try_wait_object(self, addr):
        """Return 0 when signaled (consuming a SynchronizationEvent), None when unsignaled."""
        if self._event_signal(addr) == 0:
            return None
        if self._event_type(addr) == SYNCHRONIZATION_EVENT:
            self._set_event_signal(addr, 0)
        return STATUS_SUCCESS

    def _signal_event(self, addr):
        old = self._event_signal(addr)
        if self._event_type(addr) == SYNCHRONIZATION_EVENT:
            new = 1
        else:
            new = old + 1 if old > 0 else 1
        self._set_event_signal(addr, new)
        self.trace.append(("set", self._ctx_name(), hex(addr), new))
        return old

    def _ctx_name(self):
        return self.current.name if self.current is not None else "cpu"

    # -- binding ------------------------------------------------------------
    def bind_imports(self, bound=None):
        """Bind this scheduler's stubs over the harness's imported-function slots.

        Each matching IAT slot is registered with Harness.stub_import(full_name, va, handler).
        """
        if bound is None:
            if getattr(self.h, "_stub_names", None):
                bound = self.h._stub_names
            else:
                bound = self.h.bind_imports()
        for va, full_name in bound.items():
            api = full_name.split("!")[-1]
            if api in self._handlers:
                self.h.stub_import(full_name, va, self._wrap(api))
                self.bound[api] = va
        return self.bound

    def bind_stub(self, full_name, addr):
        """Bind one named stub at an explicit slot (synthetic fixtures without an IAT)."""
        api = full_name.split("!")[-1]
        if api not in self._handlers:
            raise SchedulerError("no scheduler stub for %s" % api)
        self.h.stub_import(full_name, addr, self._wrap(api))
        self.bound[api] = addr
        return addr

    def _wrap(self, api):
        fn = self._handlers[api]

        def call(uc):
            return fn(uc)
        return call

    # -- arguments ----------------------------------------------------------
    def _arg(self, uc, idx):
        if idx == 0:
            return uc.reg_read(xc.UC_X86_REG_RCX)
        if idx == 1:
            return uc.reg_read(xc.UC_X86_REG_RDX)
        if idx == 2:
            return uc.reg_read(xc.UC_X86_REG_R8)
        if idx == 3:
            return uc.reg_read(xc.UC_X86_REG_R9)
        rsp = uc.reg_read(xc.UC_X86_REG_RSP)
        return self._read_u64(rsp + 0x28 + (idx - 4) * 8)

    # -- context creation ---------------------------------------------------
    def _next_thread_tid(self):
        tid = self.next_tid
        self.next_tid += 4
        return tid

    def create_context(self, kind, entry, args=(), name=None, tid=None,
                       stack_top=None, stop_at=()):
        if stack_top is None:
            if self._stack_slot * SCHED_STACK_SLOT >= SCHED_STACK_POOL:
                raise SchedulerError("scheduler stack pool exhausted")
            stack_base = SCHED_BASE + self._stack_slot * SCHED_STACK_SLOT
            self._stack_slot += 1
            self.uc.mem_write(stack_base, bytes(SCHED_STACK_SLOT))
            rsp = stack_base + SCHED_STACK_SLOT - 0x100
            self._write_u64(rsp, emulate.RETURN_SENTINEL)
        else:
            stack_base = None
            rsp = stack_top
        if name is None:
            name = "%s 0x%x" % (kind, entry)
        ctx = Context(kind, name, entry, tid=tid)
        ctx.stack_base = stack_base
        ctx.stack_top = rsp
        ctx.stop_at = set(stop_at)
        # set the initial register file, then save it as this context's starting uc context
        save_ctx = self.uc.context_save()
        self.uc.reg_write(xc.UC_X86_REG_RIP, entry)
        self.uc.reg_write(xc.UC_X86_REG_RSP, rsp)
        regs = (xc.UC_X86_REG_RCX, xc.UC_X86_REG_RDX, xc.UC_X86_REG_R8, xc.UC_X86_REG_R9)
        for r in (xc.UC_X86_REG_RAX, xc.UC_X86_REG_RBX, xc.UC_X86_REG_RSI, xc.UC_X86_REG_RDI,
                  xc.UC_X86_REG_RBP, xc.UC_X86_REG_R10, xc.UC_X86_REG_R11, xc.UC_X86_REG_R12,
                  xc.UC_X86_REG_R13, xc.UC_X86_REG_R14, xc.UC_X86_REG_R15) + regs:
            self.uc.reg_write(r, 0)
        self.uc.reg_write(xc.UC_X86_REG_EFLAGS, 0x202)
        for i, val in enumerate(args[:4]):
            self.uc.reg_write(regs[i], val & 0xFFFFFFFFFFFFFFFF)
        ctx.uc_ctx = self.uc.context_save()
        self.uc.context_restore(save_ctx)
        self.contexts.append(ctx)
        return ctx

    # -- API stubs ----------------------------------------------------------
    def _park_current(self, wait, uc):
        ctx = self.current
        ctx.state = "parked"
        ctx.wait = wait
        self.trace.append(("park", ctx.name, wait.get("kind"),
                           self._wait_label(wait)))
        uc.emu_stop()

    @staticmethod
    def _wait_label(wait):
        if wait.get("objects"):
            return ",".join("0x%x" % o for o in wait["objects"])
        if wait.get("object") is not None:
            return "0x%x" % wait["object"]
        if wait.get("kind") == "delay":
            return "tick:%d" % wait["wake_tick"]
        return wait.get("kind", "?")

    def _api_KeInitializeEvent(self, uc):
        addr = self._arg(uc, 0)
        event_type = self._arg(uc, 1) & 0xFF
        state = self._arg(uc, 2) & 0xFF
        self._init_event(addr, event_type, state)
        self.trace.append(("init_event", self._ctx_name(), hex(addr), event_type, state))
        return STATUS_SUCCESS

    def _api_KeSetEvent(self, uc):
        return self._signal_event(self._arg(uc, 0))

    def _api_KeResetEvent(self, uc):
        addr = self._arg(uc, 0)
        old = self._event_signal(addr)
        self._set_event_signal(addr, 0)
        return old

    def _api_KeClearEvent(self, uc):
        self._set_event_signal(self._arg(uc, 0), 0)
        return 0

    def _timeout_ticks(self, ptr, base=None):
        if not ptr:
            return None
        value = struct.unpack("<q", self.uc.mem_read(ptr, 8))[0]
        if value == 0:
            return 0
        return self._due_to_tick(value, base)

    def _due_to_tick(self, value, base=None):
        if base is None:
            base = self.tick
        if value < 0:
            return base + max(1, (-value + 9999) // 10000)
        if value == 0:
            return base
        return max(base, value // 10000)

    def _wait_single(self, uc, addr, timeout_ptr):
        if self._try_wait_object(addr) is not None:
            return STATUS_SUCCESS
        wait = {"kind": "single", "object": addr}
        if timeout_ptr:
            due = self._timeout_ticks(timeout_ptr)
            if due == 0:
                return STATUS_TIMEOUT
            if due is not None:
                wait["wake_tick"] = due
        self._park_current(wait, uc)
        return STATUS_SUCCESS

    def _api_KeWaitForSingleObject(self, uc):
        addr = self._arg(uc, 0)
        timeout_ptr = self._arg(uc, 4)
        return self._wait_single(uc, addr, timeout_ptr)

    def _try_wait_multiple(self, objects, wait_type):
        if not objects:
            return None
        if wait_type == 1:            # WaitAny (wdm WAIT_TYPE: WaitAll = 0, WaitAny = 1)
            for i, addr in enumerate(objects):
                if self._try_wait_object(addr) is not None:
                    return i
            return None
        # WaitAll: check every object before consuming any SynchronizationEvent
        signals = [self._event_signal(addr) != 0 for addr in objects]
        if all(signals):
            for addr in objects:
                if self._event_type(addr) == SYNCHRONIZATION_EVENT:
                    self._set_event_signal(addr, 0)
            return 0
        return None

    def _api_KeWaitForMultipleObjects(self, uc):
        count = self._arg(uc, 0)
        array_ptr = self._arg(uc, 1)
        wait_type = self._arg(uc, 2) & 0xFFFFFFFF
        # KeWaitForMultipleObjects(Count, Object[], WaitType, WaitReason, WaitMode, Alertable,
        #                          Timeout, WaitBlockArray): Timeout is argument 7 (index 6).
        timeout_ptr = self._arg(uc, 6)
        objects = [self._read_u64(array_ptr + i * 8) for i in range(count)]
        result = self._try_wait_multiple(objects, wait_type)
        if result is not None:
            return result
        wait = {"kind": "multiple", "objects": objects, "wait_type": wait_type,
                "object": objects[0] if objects else None}
        if timeout_ptr:
            due = self._timeout_ticks(timeout_ptr)
            if due == 0:
                return STATUS_TIMEOUT
            if due is not None:
                wait["wake_tick"] = due
        self._park_current(wait, uc)
        return STATUS_SUCCESS

    def _api_KeInitializeDpc(self, uc):
        dpc = self._arg(uc, 0)
        routine = self._arg(uc, 1)
        context = self._arg(uc, 2)
        self.dpcs[dpc] = {"routine": routine, "context": context, "queued": False}
        self.trace.append(("init_dpc", self._ctx_name(), hex(dpc), hex(routine)))
        return 0

    def _queue_dpc(self, dpc_addr, sys1=0, sys2=0):
        meta = self.dpcs.get(dpc_addr)
        if meta is None or meta["queued"]:
            return 0
        meta["queued"] = True
        ctx = self.create_context(
            "dpc", meta["routine"],
            args=(dpc_addr, meta["context"], sys1, sys2),
            name="DPC 0x%x" % meta["routine"])
        ctx.dpc_addr = dpc_addr
        self.trace.append(("queue_dpc", self._ctx_name(), hex(dpc_addr), ctx.name))
        return 1

    def _api_KeInsertQueueDpc(self, uc):
        dpc = self._arg(uc, 0)
        sys1 = self._arg(uc, 1)
        sys2 = self._arg(uc, 2)
        return self._queue_dpc(dpc, sys1, sys2)

    def _api_KeInitializeTimer(self, uc):
        timer = self._arg(uc, 0)
        self.timers[timer] = {"period": 0}
        return 0

    def _api_KeInitializeTimerEx(self, uc):
        timer = self._arg(uc, 0)
        timer_type = self._arg(uc, 1) & 0xFFFFFFFF
        self.timers[timer] = {"period": 0, "type": timer_type}
        return 0

    def _schedule_timer(self, timer, due_value, period_value, dpc):
        due_tick = self._due_to_tick(struct.unpack("<q", struct.pack("<Q", due_value))[0])
        period_ticks = 0
        if period_value:
            p = struct.unpack("<q", struct.pack("<Q", period_value))[0]
            if p < 0:
                period_ticks = max(1, (-p + 9999) // 10000)
            elif p > 0:
                period_ticks = max(1, p // 10000)
        entry = {"timer": timer, "due": due_tick, "period": period_ticks, "dpc": dpc}
        self.timer_queue.append(entry)
        self.trace.append(("set_timer", self._ctx_name(), hex(timer), due_tick, hex(dpc)))
        return 0

    def _api_KeSetTimer(self, uc):
        return self._schedule_timer(self._arg(uc, 0), self._arg(uc, 1), 0, self._arg(uc, 2))

    def _api_KeSetTimerEx(self, uc):
        return self._schedule_timer(self._arg(uc, 0), self._arg(uc, 1),
                                    self._arg(uc, 2) & 0xFFFFFFFF, self._arg(uc, 3))

    def _api_PsCreateSystemThread(self, uc):
        handle_ptr = self._arg(uc, 0)
        start_routine = self._arg(uc, 5)
        start_context = self._arg(uc, 6)
        tid = self._next_thread_tid()
        ctx = self.create_context("thread", start_routine, args=(start_context,),
                                  name="Tid %d" % tid, tid=tid)
        if handle_ptr:
            self._write_u64(handle_ptr, 0xFFFF0000 + (tid & 0xFFFF))
        self.trace.append(("create_thread", self._ctx_name(), ctx.name, hex(start_routine)))
        return STATUS_SUCCESS

    def _api_KeDelayExecutionThread(self, uc):
        interval_ptr = self._arg(uc, 2)
        ticks = max(1, (-struct.unpack("<q", self.uc.mem_read(interval_ptr, 8))[0]
                        + 9999) // 10000)
        self._park_current({"kind": "delay", "wake_tick": self.tick + ticks}, uc)
        return STATUS_SUCCESS

    def _api_VideoPortQueueDpc(self, uc):
        ext = self._arg(uc, 0)
        routine = self._arg(uc, 1)
        context = self._arg(uc, 2)
        ctx = self.create_context("dpc", routine, args=(ext, context),
                                  name="DPC 0x%x" % routine)
        self.trace.append(("queue_dpc", self._ctx_name(), hex(routine), ctx.name))
        return 1

    def _api_VideoPortStartTimer(self, uc):
        ext = self._arg(uc, 0)
        if self.hw_timer:
            self.timer_queue.append({"timer": None, "due": self.tick + 1, "period": 0,
                                     "dpc": None, "routine": self.hw_timer,
                                     "args": (ext,)})
            self.trace.append(("start_timer", self._ctx_name(), hex(self.hw_timer)))
        return 0

    def _api_VideoPortCreateEvent(self, uc):
        # VP_STATUS VideoPortCreateEvent(PVOID HwDeviceExtension, ULONG EventFlag,
        #                                PVOID Unused, PVOID *ppEvent)
        _ext = self._arg(uc, 0)
        event_flag = self._arg(uc, 1) & 0xFFFFFFFF
        _unused = self._arg(uc, 2)
        out_ptr = self._arg(uc, 3)
        addr = self._alloc(KEVENT_SIZE)
        # video.h flag encoding: bit 0 set = NOTIFICATION_EVENT; clear = SYNCHRONIZATION_EVENT.
        # KEVENT.Type is the opposite numbering (0 NotificationEvent, 1 SynchronizationEvent).
        event_type = NOTIFICATION_EVENT if (event_flag & EVENT_TYPE_MASK) \
            else SYNCHRONIZATION_EVENT
        initial = 1 if (event_flag & INITIAL_EVENT_SIGNALED) else 0
        self._init_event(addr, event_type, initial)
        if out_ptr:
            self._write_u64(out_ptr, addr)
        self.trace.append(("create_event", self._ctx_name(), hex(addr), event_type, initial))
        return STATUS_SUCCESS

    def _api_VideoPortSetEvent(self, uc):
        # LONG VideoPortSetEvent(PVOID HwDeviceExtension, PEVENT pEvent)
        return self._signal_event(self._arg(uc, 1))

    def _api_VideoPortWaitForSingleObject(self, uc):
        # VP_STATUS VideoPortWaitForSingleObject(PVOID HwDeviceExtension, PVOID Object,
        #                                        PLARGE_INTEGER Timeout)
        addr = self._arg(uc, 1)
        timeout_ptr = self._arg(uc, 2)
        return self._wait_single(uc, addr, timeout_ptr)

    def _api_VideoPortSynchronizeExecution(self, uc):
        _ext = self._arg(uc, 0)
        _priority = self._arg(uc, 1)
        routine = self._arg(uc, 2)
        context = self._arg(uc, 3)
        sync_event = self._alloc(KEVENT_SIZE)
        self._init_event(sync_event, SYNCHRONIZATION_EVENT, 0)
        isr = self.create_context("isr", routine, args=(context,),
                                  name="ISR 0x%x" % routine)
        isr.sync_event = sync_event
        self.sync_results[sync_event] = 0
        self._park_current({"kind": "sync", "object": sync_event, "isr": isr}, uc)
        return 0

    # -- scheduler loop -----------------------------------------------------
    def _next_wake_tick(self):
        ticks = []
        for entry in self.timer_queue:
            if entry["due"] > self.tick:
                ticks.append(entry["due"])
        for c in self.contexts:
            if c.state == "parked" and c.wait and c.wait.get("wake_tick") is not None:
                if c.wait["wake_tick"] > self.tick:
                    ticks.append(c.wait["wake_tick"])
        return min(ticks) if ticks else None

    def _fire_timers(self):
        fired = False
        remaining = []
        for entry in self.timer_queue:
            if entry["due"] <= self.tick:
                fired = True
                self.trace.append(("timer_fire", entry.get("timer"), self.tick))
                if "routine" in entry:
                    ctx = self.create_context("dpc", entry["routine"], args=entry["args"],
                                              name="DPC 0x%x" % entry["routine"])
                    self.trace.append(("timer_dpc", "timer", ctx.name))
                elif entry["dpc"]:
                    self._queue_dpc(entry["dpc"], 0, 0)
                if entry["period"]:
                    entry = dict(entry)
                    entry["due"] = self.tick + entry["period"]
                    remaining.append(entry)
            else:
                remaining.append(entry)
        self.timer_queue = remaining
        return fired

    def _wake(self, ctx, result):
        ctx.state = "runnable"
        ctx.wait = None
        ctx.resume_rax = result
        self.trace.append(("wake", ctx.name, hex(ctx.rip), result & 0xFFFFFFFF, self.tick))

    def _poll_waiters(self):
        for ctx in self.contexts:
            if ctx.state != "parked" or not ctx.wait:
                continue
            w = ctx.wait
            kind = w["kind"]
            if kind == "single":
                if self._try_wait_object(w["object"]) is not None:
                    self._wake(ctx, STATUS_SUCCESS)
                elif w.get("wake_tick") is not None and self.tick >= w["wake_tick"]:
                    self._wake(ctx, STATUS_TIMEOUT)
            elif kind == "multiple":
                result = self._try_wait_multiple(w["objects"], w["wait_type"])
                if result is not None:
                    self._wake(ctx, result)
                elif w.get("wake_tick") is not None and self.tick >= w["wake_tick"]:
                    self._wake(ctx, STATUS_TIMEOUT)
            elif kind == "delay":
                if self.tick >= w["wake_tick"]:
                    self._wake(ctx, STATUS_SUCCESS)
            elif kind == "sync":
                obj = w["object"]
                if self._event_signal(obj) != 0:
                    if self._event_type(obj) == SYNCHRONIZATION_EVENT:
                        self._set_event_signal(obj, 0)
                    result = self.sync_results.pop(obj, 0)
                    self._wake(ctx, result)

    def _pick_ready(self, ready):
        if self.script:
            token = self.script.pop(0)
            for ctx in ready:
                if token in (ctx.name, ctx.kind, ctx.name.split(" ")[0]):
                    return ctx
            raise SchedulerError("script expected %r; runnable: %s" % (
                token, [c.name for c in ready]))
        if self.rng is not None:
            return self.rng.choice(ready)
        return ready[0]

    def _mark_done(self, ctx, value):
        ctx.state = "done"
        ctx.return_value = value & 0xFFFFFFFFFFFFFFFF
        self.trace.append(("done", ctx.name, ctx.return_value, self.tick))
        if ctx.dpc_addr in self.dpcs:
            self.dpcs[ctx.dpc_addr]["queued"] = False
        if ctx.kind == "isr" and ctx.sync_event is not None:
            self._set_event_signal(ctx.sync_event, 1)
            self.sync_results[ctx.sync_event] = ctx.return_value & 0xFFFFFFFF
            self.trace.append(("isr_done", ctx.name, hex(ctx.sync_event)))

    def _run_one(self, ctx):
        self.current = ctx
        ctx.state = "running"
        self.h.stop_reason = None
        self.h.stop_at_addrs = set(ctx.stop_at)
        self.h._count = 0
        self.uc.context_restore(ctx.uc_ctx)
        if ctx.resume_rax is not None:
            self.uc.reg_write(xc.UC_X86_REG_RAX, ctx.resume_rax & 0xFFFFFFFFFFFFFFFF)
            ctx.resume_rax = None
        self.trace.append(("run", ctx.name, ctx.state, self.tick, ctx.rip))
        error = None
        try:
            self.uc.emu_start(ctx.rip, 0)
        except unicorn.UcError as e:
            error = e
        rip = self.uc.reg_read(xc.UC_X86_REG_RIP)
        if error is not None:
            if (rip in (emulate.RETURN_SENTINEL, emulate.RETURN_SENTINEL + 1)
                    or self.h.stop_reason == "returned"):
                ctx.uc_ctx = self.uc.context_save()
                ctx.rip = rip
                self._mark_done(ctx, self.uc.reg_read(xc.UC_X86_REG_RAX))
            else:
                raise emulate.EmulationError(
                    "scheduler emulation failed in %s at rip=0x%x: %s" % (ctx.name, rip, error))
        else:
            ctx.uc_ctx = self.uc.context_save()
            ctx.rip = rip
            if ctx.state == "running":
                if self.h.stop_reason == "stopped_at":
                    ctx.stopped_at = rip
                    self.trace.append(("stopped", ctx.name, hex(rip), self.tick))
                    self._mark_done(ctx, self.uc.reg_read(xc.UC_X86_REG_RAX))
                elif (rip in (emulate.RETURN_SENTINEL, emulate.RETURN_SENTINEL + 1)
                        or self.h.stop_reason == "returned"):
                    self._mark_done(ctx, self.uc.reg_read(xc.UC_X86_REG_RAX))
                elif self.h.stop_reason == "capped":
                    ctx.state = "runnable"
                    self.trace.append(("capped", ctx.name, self.tick))
                else:
                    # emu_stop with no scheduler state change: treat as yielded runnable
                    ctx.state = "runnable"
            elif ctx.state == "parked":
                ctx.wait_rip = rip
        self.current = None

    def run(self, max_steps=2000):
        self.status = None
        for _step in range(max_steps):
            self._fire_timers()
            self._poll_waiters()
            ready = [c for c in self.contexts if c.state == "runnable"]
            if not ready:
                nxt = self._next_wake_tick()
                if nxt is not None:
                    self.tick = nxt
                    continue
                if any(c.state == "parked" for c in self.contexts):
                    self.status = "deadlock"
                else:
                    self.status = "complete"
                break
            ctx = self._pick_ready(ready)
            self._run_one(ctx)
        else:
            self.status = "step_limit"
        return self.report()

    def report(self):
        rows = [c.snapshot(self.h.base) for c in self.contexts]
        lines = []
        status = self.status or "not-run"
        lines.append("%s: %d context(s) at tick %d" % (status, len(self.contexts), self.tick))
        for r in rows:
            wait = r["wait_object"] if r["wait_object"] is not None else "-"
            rip = r.get("wait_rip", r["rip"])
            off = ""
            if r.get("rip_offset"):
                off = " (module offset %s)" % r["rip_offset"]
            lines.append("  %-8s %-18s state=%-8s wait=%s rip=%s%s" % (
                r["kind"], r["name"], r["state"], wait, rip, off))
        return {
            "status": status,
            "tick": self.tick,
            "contexts": rows,
            "interleaving": [e[1] for e in self.trace if e[0] == "run"],
            "trace": self.trace,
            "text": "\n".join(lines),
        }
