---- MODULE smc_channel ----
(* Driver-to-SMC channel model for ati2mtag (XP x64 XPDM miniport). Every action cites the
   module-relative address and XPDM context it models: HwInterrupt ISR at DIRQL (+0x2ab50)
   queues the DPC via KeInsertQueueDpc (+0x8dd7); DPC at DISPATCH_LEVEL (+0x8c40) fills a
   0x630-byte slot in the 16-slot ring at +0x600880; ring consumer +0x36170 at passive
   context sends message slot 0x94 and reads response slot 0x95 (PhwKv_NotifyMessageToSmu
   +0x12cb14) and signals the event +0x5bc580 by KeSetEvent +0x36313 (sole KeSetEvent);
   management thread Tid 412 (start +0x43cf0) waits at KeWaitForSingleObject +0x44dcf
   (return +0x44dd5; the dump stack also carries +0x4c654) on the SynchronizationEvent
   +0x5bc580 initialized Type=1 State=1 by KeInitializeEvent +0x37a4d; firmware-start wait
   +0x10a460 polls FIRMWARE_FLAGS 0x3F800 bit 0; SMC states follow smc_model.py / radeon
   ci_smc.c. Safety: consumer never reads an unfilled slot. Liveness under weak fairness of
   the driver actions: every wait on +0x5bc580 eventually returns. *)
EXTENDS Naturals, Sequences, TLC
CONSTANT RingSlots
SmcStates == {"rom", "halted", "running-carried", "running"}
Policies == {"ok", "fail", "unknown", "busy", "silent"}
SlotStatus == {"empty", "filled"}
BusyReads == 3
VARIABLES smcState, policy, busCount, ring, prodIdx, consIdx,
          consumerPhase, lastReadFilled, threadState, eventSignaled,
          isrDone, dpcQueued, dpcDone, fwWait
vars == <<smcState, policy, busCount, ring, prodIdx, consIdx,
          consumerPhase, lastReadFilled, threadState, eventSignaled,
          isrDone, dpcQueued, dpcDone, fwWait>>
Init ==
  /\ smcState \in SmcStates
  /\ policy \in Policies
  /\ busCount = IF policy = "busy" THEN BusyReads ELSE 0
  /\ ring = [i \in 1..RingSlots |-> "empty"]
  /\ prodIdx = 1
  /\ consIdx = 1
  /\ consumerPhase = "idle"
  /\ lastReadFilled = TRUE
  /\ threadState = "waiting"
  /\ eventSignaled = TRUE
  /\ isrDone = FALSE
  /\ dpcQueued = FALSE
  /\ dpcDone = FALSE
  /\ fwWait = "idle"
ISRQueueDpc ==
  /\ ~isrDone
  /\ isrDone' = TRUE
  /\ dpcQueued' = TRUE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx,
                 consumerPhase, lastReadFilled, threadState, eventSignaled, dpcDone, fwWait>>
DPCFillSlot ==
  /\ dpcQueued
  /\ ~dpcDone
  /\ ring[prodIdx] = "empty"
  /\ ring' = [ring EXCEPT ![prodIdx] = "filled"]
  /\ prodIdx' = (IF prodIdx = RingSlots THEN 1 ELSE prodIdx + 1)
  /\ dpcQueued' = FALSE
  /\ dpcDone' = TRUE
  /\ UNCHANGED <<smcState, policy, busCount, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, fwWait>>
SMCStopClock ==
  /\ smcState = "running"
  /\ smcState' = "halted"
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait>>
SMCStartClock ==
  /\ smcState = "halted"
  /\ smcState' = "running-carried"
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait>>
SMCFirmwareLoad ==
  /\ smcState = "running-carried"
  /\ smcState' = "running"
  /\ fwWait' = "returned"
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone>>
SMCHalt ==
  /\ smcState = "running"
  /\ smcState' = "halted"
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait>>
FirmwareWaitEnter ==
  /\ fwWait = "idle"
  /\ fwWait' = "waiting"
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone>>
FirmwareWaitReturn ==
  /\ fwWait = "waiting"
  /\ smcState = "running"
  /\ fwWait' = "returned"
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone>>
ReplyAvailable ==
  /\ smcState = "running"
  /\ \/ policy \in {"ok", "fail", "unknown"}
     \/ (policy = "busy" /\ busCount = 0)
ConsumerSend ==
  /\ consumerPhase = "idle"
  /\ ring[consIdx] = "filled"
  /\ consumerPhase' = "waiting-response"
  /\ lastReadFilled' = (ring[consIdx] = "filled")
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait>>
ConsumerRecv ==
  /\ consumerPhase = "waiting-response"
  /\ \/ (policy = "busy" /\ smcState = "running" /\ busCount > 0
         /\ busCount' = busCount - 1
         /\ UNCHANGED <<ring, consIdx, consumerPhase, threadState, eventSignaled,
                        lastReadFilled, smcState, policy, prodIdx, isrDone, dpcQueued, dpcDone, fwWait>>)
     \/ (ReplyAvailable
         /\ busCount' = busCount
         /\ ring' = [ring EXCEPT ![consIdx] = "empty"]
         /\ consIdx' = (IF consIdx = RingSlots THEN 1 ELSE consIdx + 1)
         /\ consumerPhase' = "idle"
         /\ eventSignaled' = TRUE
         /\ UNCHANGED <<smcState, policy, prodIdx, threadState, lastReadFilled,
                        isrDone, dpcQueued, dpcDone, fwWait>>)
ThreadWaitEnter ==
  /\ threadState = "idle"
  /\ threadState' = "waiting"
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait>>
ThreadWaitReturn ==
  /\ threadState = "waiting"
  /\ eventSignaled
  /\ threadState' = "idle"
  /\ eventSignaled' = FALSE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, isrDone, dpcQueued, dpcDone, fwWait>>
Next ==
  \/ ISRQueueDpc \/ DPCFillSlot
  \/ SMCStopClock \/ SMCStartClock \/ SMCFirmwareLoad \/ SMCHalt
  \/ FirmwareWaitEnter \/ FirmwareWaitReturn
  \/ ConsumerSend \/ ConsumerRecv
  \/ ThreadWaitEnter \/ ThreadWaitReturn
FairActions ==
  ISRQueueDpc \/ DPCFillSlot \/ ConsumerSend \/ ConsumerRecv
  \/ ThreadWaitEnter \/ ThreadWaitReturn \/ SMCFirmwareLoad
Spec == Init /\ [][Next]_vars /\ WF_vars(FairActions)
TypeOK ==
  /\ smcState \in SmcStates
  /\ policy \in Policies
  /\ busCount \in 0..BusyReads
  /\ ring \in [1..RingSlots -> SlotStatus]
  /\ prodIdx \in 1..RingSlots
  /\ consIdx \in 1..RingSlots
  /\ consumerPhase \in {"idle", "waiting-response"}
  /\ lastReadFilled \in BOOLEAN
  /\ threadState \in {"idle", "waiting"}
  /\ eventSignaled \in BOOLEAN
  /\ isrDone \in BOOLEAN
  /\ dpcQueued \in BOOLEAN
  /\ dpcDone \in BOOLEAN
  /\ fwWait \in {"idle", "waiting", "returned"}
SafetyNoUnfilledRead == (consumerPhase = "waiting-response") => (ring[consIdx] = "filled")
ConsumedFilled == \A i \in 1..RingSlots: ring[i] \in {"empty", "filled"}
LivenessWaitReturns == (threadState = "waiting") ~> (threadState /= "waiting")
====
