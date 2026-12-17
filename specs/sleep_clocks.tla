---- MODULE sleep_clocks ----
(* Sleep, clocks and DPM levels (plan/0013#sleep-and-clocks-in-the-model).
   EXTENDS smc_channel and adds the XP x64 XPDM power/DPM form:
     - HwSetPowerState (+0x7aa650) and HwGetPowerState (+0x7aa540) are passive VideoPort
       callbacks in VIDEO_HW_INITIALIZATION_DATA (test_xpdm_map.py pins both), not the WDDM
       atikmdag DxgkDdiSetPowerState form. D0 <-> D3 moves through BACO halt/exit.
     - BACO entry/exit is the SMC clock stop/start of smc_model.py: halted is clock off
       (CLOCK_CNTL_0 CK_DISABLE set, PC 0), clock on returns to running (image carried across
       the halt, cikd.h:74/75, ci_smc.c:137-153).
     - PhwCIslands_ForceDPMHighest (+0x10e8f8) / ForceDPMLowest (+0x110104) write SMC index
       0xc0200014 TARGET_AND_CURRENT_PROFILE_INDEX (cikd.h:115) and wait for the level field
       (mask 0x1f0000) to reach the request. Reference levels from
       work/rea/clock-table-delta-brief.md and cikd/smu7 tables: idle sclk 300 / mclk 150 MHz,
       boost 1040 / 1300 MHz.
   Properties: a sleep entry is always matched by a wake that re-reaches a running SMC or
   fails loudly (SleepWakeMatched); a DPM change request always completes or times out
   (DpmCompletes). No guest sleep test follows from this model; S3-RESET-READING.md governs. *)
EXTENDS smc_channel, Naturals

VARIABLES powerState, wakeFailed, dpmRequest, dpmTimedOut, currentSclk, currentMclk, dpmLevel

newvars == <<powerState, wakeFailed, dpmRequest, dpmTimedOut, currentSclk, currentMclk, dpmLevel>>
allvars == <<vars, newvars>>

IdleSclk == 300
IdleMclk == 150
BoostSclk == 1040
BoostMclk == 1300

SleepInit ==
  /\ Init
  /\ powerState = "D0"
  /\ wakeFailed = FALSE
  /\ dpmRequest = "none"
  /\ dpmTimedOut = FALSE
  /\ currentSclk = IdleSclk
  /\ currentMclk = IdleMclk
  /\ dpmLevel = 0

HwSetPowerStateD3 ==
  (* HwSetPowerState (+0x7aa650) D0 -> D3: enters BACO halt, SMC clock off, state halted *)
  /\ powerState = "D0"
  /\ powerState' = "D3"
  /\ smcState' = "halted"
  /\ wakeFailed' = FALSE
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 dpmRequest, dpmTimedOut, currentSclk, currentMclk, dpmLevel>>

HwSetPowerStateD0 ==
  (* HwSetPowerState D3 -> D0: BACO exit and wake must re-reach a running SMC or fail loudly:
     either the firmware is loaded and started (running), or wakeFailed is set for the call. *)
  /\ powerState = "D3"
  /\ dpmRequest = "none"
  /\ \/ (powerState' = "D0" /\ smcState' = "running" /\ wakeFailed' = FALSE)
     \/ (powerState' = "D0" /\ smcState' = "halted" /\ wakeFailed' = TRUE)
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 dpmRequest, dpmTimedOut, currentSclk, currentMclk, dpmLevel>>

BacoEntry ==
  (* BACO entry: clock off, halted, PC 0; only from D0 when SMC is running *)
  /\ powerState = "D0"
  /\ smcState = "running"
  /\ smcState' = "halted"
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 powerState, wakeFailed, dpmRequest, dpmTimedOut, currentSclk, currentMclk, dpmLevel>>

BacoExitRunning ==
  (* BACO exit with firmware load: clock on, running-carried -> running *)
  /\ powerState = "D0"
  /\ smcState = "halted"
  /\ smcState' = "running"
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 powerState, wakeFailed, dpmRequest, dpmTimedOut, currentSclk, currentMclk, dpmLevel>>

DpmForceHigh ==
  (* PhwCIslands_ForceDPMHighest: request boost level via 0xc0200014 field +0x0 mask 0x1f0000 *)
  /\ dpmRequest = "none"
  /\ powerState = "D0"
  /\ dpmRequest' = "highest"
  /\ dpmTimedOut' = FALSE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeFailed, currentSclk, currentMclk, dpmLevel>>

DpmForceLow ==
  (* PhwCIslands_ForceDPMLowest: request idle level *)
  /\ dpmRequest = "none"
  /\ powerState = "D0"
  /\ dpmRequest' = "lowest"
  /\ dpmTimedOut' = FALSE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeFailed, currentSclk, currentMclk, dpmLevel>>

DpmComplete ==
  (* SMC acknowledges the DPM change: level reaches boost or idle reference *)
  /\ dpmRequest /= "none"
  /\ dpmRequest' = "none"
  /\ dpmTimedOut' = FALSE
  /\ \/ (dpmRequest = "highest" /\ currentSclk' = BoostSclk /\ currentMclk' = BoostMclk
         /\ dpmLevel' = 2)
     \/ (dpmRequest = "lowest" /\ currentSclk' = IdleSclk /\ currentMclk' = IdleMclk
         /\ dpmLevel' = 0)
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeFailed>>

DpmTimeout ==
  (* an unanswered DPM change times out loudly instead of lingering *)
  /\ dpmRequest /= "none"
  /\ dpmRequest' = "none"
  /\ dpmTimedOut' = TRUE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeFailed, currentSclk, currentMclk, dpmLevel>>

HwGetPowerStateRead ==
  (* HwGetPowerState (+0x7aa540): passive read of the current D-state; no state change. *)
  /\ powerState \in {"D0", "D3"}
  /\ UNCHANGED allvars

SleepNext ==
  \/ (Next /\ UNCHANGED newvars)
  \/ HwSetPowerStateD3 \/ HwSetPowerStateD0 \/ BacoEntry \/ BacoExitRunning
  \/ HwGetPowerStateRead
  \/ DpmForceHigh \/ DpmForceLow \/ DpmComplete \/ DpmTimeout

SleepSpec == SleepInit /\ [][SleepNext]_allvars /\ WF_allvars(SleepNext)
  /\ WF_allvars(HwSetPowerStateD0) /\ WF_allvars(DpmComplete \/ DpmTimeout)

SleepTypeOK ==
  /\ TypeOK
  /\ powerState \in {"D0", "D3"}
  /\ wakeFailed \in BOOLEAN
  /\ dpmRequest \in {"none", "highest", "lowest"}
  /\ dpmTimedOut \in BOOLEAN
  /\ currentSclk \in {300, 1040}
  /\ currentMclk \in {150, 1300}
  /\ dpmLevel \in 0..2

SleepReferences ==
  (* reference clock ladder from the ROM/amdgpu: idle 300/150, boost 1040/1300 MHz *)
  /\ IdleSclk = 300 /\ IdleMclk = 150
  /\ BoostSclk = 1040 /\ BoostMclk = 1300

SleepWakeMatched == (powerState = "D3") ~> (powerState = "D0" /\ (smcState = "running" \/ wakeFailed))

DpmCompletes == (dpmRequest /= "none") ~> (dpmRequest = "none" \/ dpmTimedOut)
====
