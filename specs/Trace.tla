---- MODULE Trace ----
(* Trace validation for smc_channel.tla (plan/0013#trace-validation-against-hardware).
   The hardware SMC trace is write-only (QEMU vfio_region_write region5 offsets 0x200..0x21c),
   so the trace spec observes only the normalized index-write events (and, for emulated
   traces, data-read events are accepted without constraining read values). All channel state
   variables are left unconstrained by the trace, as the hardware trace does not observe them.
   A trace event with an op outside the observed set or an index outside the SMC register map
   is rejected (TraceMatched fails at that l). *)
EXTENDS smc_channel, Json, IOUtils, Sequences, TLC

JsonFile ==
    IF "JSON" \in DOMAIN IOEnv THEN IOEnv.JSON
    ELSE "../traces/hardware-smc-trace.ndjson"

TraceLog == TLCEval(
    LET all == ndJsonDeserialize(JsonFile)
    IN SelectSeq(all, LAMBDA x :
        /\ "tag" \in DOMAIN x
        /\ x.tag = "trace"
        /\ "event" \in DOMAIN x))

ASSUME Len(TraceLog) > 0

VARIABLE l
traceVars == <<l>>

ObservedIndex(v) ==
    (* 0x80000000 RESET_CNTL, 0x80000004 CLOCK_CNTL_0, 0x80000010 MISC_CNTL, 0x80000370 SMC_PC_C,
       0x3F800 FIRMWARE_FLAGS; addresses are strings because TLC's ints are signed 32-bit *)
    v \in {"0x80000000", "0x80000004", "0x80000010", "0x80000370", "0x3f800"}

TraceInit == Init /\ l = 1

TraceIndexStep ==
    /\ l <= Len(TraceLog)
    /\ LET ev == TraceLog[l].event IN
       /\ ev.op = "index"
       /\ ev.pair = 0
       /\ ObservedIndex(ev.value)
    /\ l' = l + 1
    /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                    lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued,
                    dpcDone, fwWait>>

TraceReadStep ==
    (* an emulated trace's data read is an observation of the SMC model, not a hardware write *)
    /\ l <= Len(TraceLog)
    /\ LET ev == TraceLog[l].event IN
       /\ ev.op = "data-read"
       /\ ev.pair = 0
    /\ l' = l + 1
    /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                    lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued,
                    dpcDone, fwWait>>

TraceNext == TraceIndexStep \/ TraceReadStep

TraceSpec == TraceInit /\ [][TraceNext]_<<vars, l>> /\ WF_<<vars, l>>(TraceNext)

TraceMatched == <>(l > Len(TraceLog))
====
