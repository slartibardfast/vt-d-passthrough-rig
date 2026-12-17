---- MODULE sleep_clocks ----
(* Sleep, clocks and DPM levels (plan/0013#sleep-and-clocks-in-the-model).
   EXTENDS smc_channel with the XP x64 XPDM power/DPM form:
     - HwSetPowerState (+0x7aa650) and HwGetPowerState (+0x7aa540) are passive VideoPort
       callbacks in VIDEO_HW_INITIALIZATION_DATA (tests/test_xpdm_map.py pins both), not the
       WDDM atikmdag DxgkDdiSetPowerState form: XP x64's video port calls the miniport and
       the miniport moves the hardware itself through VideoPort/BACO helpers.
     - BACO entry puts the SMC in the halted clock-off state (cikd.h:74/75 CLOCK_CNTL_0
       CK_DISABLE, ci_smc.c:137-153); BACO exit turns the clock on to running-carried and the
       firmware start returns to running, or, when no image is loaded to start, the wake
       times out loudly (wakeFailed).
     - ForceDPMHighest/ForceDPMLowest: plan/0012 names them at 0x10e8f8/0x110104 and the rig's
       regs map (work/maps/regs-f6f2e686.tsv, FUN_0010e8f8/FUN_00110104) shows each writing
       index 0xc0200014 and waiting on it. In the XP x64 miniport this is a PECI/PowerPlay helper
       called in passive context, not a WDDM DPM callback.
     - The register TARGET_AND_CURRENT_PROFILE_INDEX (0xc0200014, cikd.h:115) carries the
       fields smu_7_0_1_sh_mask.h names: CURRENT_STATE bits 4..7 (mask 0xf0) = DPM level,
       CURR_MCLK_INDEX bits 8..11 (mask 0xf00), CURR_SCLK_INDEX bits 16..20 (mask 0x1f0000).
       The model carries those fields as dpmLevel / currMclkIndex / currSclkIndex; 0x1f0000 is
       the SCLK index field, not the level. Reference clock entries from the ROM/amdgpu
       (work/rea/clock-table-delta-brief.md): entry 0 boost 1040/1300 MHz, entry 2 idle
       300/150 MHz.
   Properties: a sleep entry is always matched by a wake that re-reaches a running SMC or fails
   loudly (SleepWakeMatched); a DPM change request always completes or times out (DpmCompletes).
   No guest sleep test follows from this model; S3-RESET-READING.md governs. *)
EXTENDS smc_channel, Naturals

WakeWaitLimit == 2
DpmWaitLimit == 2

VARIABLES powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
          dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
          currSclkIndex, currMclkIndex,
          dpmTargetLevel, dpmTargetSclkIndex, dpmTargetMclkIndex, dpmFirmwareDone

newvars == <<powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
             dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
             currSclkIndex, currMclkIndex,
             dpmTargetLevel, dpmTargetSclkIndex, dpmTargetMclkIndex, dpmFirmwareDone>>

allvars == <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
             lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
             powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
             dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
             currSclkIndex, currMclkIndex,
             dpmTargetLevel, dpmTargetSclkIndex, dpmTargetMclkIndex, dpmFirmwareDone>>

SclkMhz(idx) == CASE idx = 0 -> 1040 [] idx = 2 -> 300 [] OTHER -> 0
MclkMhz(idx) == CASE idx = 0 -> 1300 [] idx = 2 -> 150 [] OTHER -> 0

SleepReferences ==
  /\ SclkMhz(0) = 1040 /\ MclkMhz(0) = 1300
  /\ SclkMhz(2) = 300 /\ MclkMhz(2) = 150

ASSUME SleepReferences

SleepInit ==
  /\ Init
  /\ powerState = "D0"
  /\ wakeState = "none"
  /\ wakeWaits = 0
  /\ wakeFailed = FALSE
  /\ imageLoaded \in BOOLEAN
  /\ (smcState /= "running" \/ imageLoaded)
  /\ dpmRequest = "none"
  /\ dpmOutcome = "none"
  /\ dpmWaits = 0
  /\ dpmLevel = 0
  /\ currSclkIndex = 2
  /\ currMclkIndex = 2
  /\ dpmTargetLevel = 0
  /\ dpmTargetSclkIndex = 2
  /\ dpmTargetMclkIndex = 2
  /\ dpmFirmwareDone = FALSE

(* In D0 the smc_channel actions continue outside the wake window and never start a firmware
   image that is not loaded; in D3 they continue but the SMC stays halted (no
   halted->running-carried move; SleepCoherence holds it over every state). *)
ChannelStepD0 ==
  /\ powerState = "D0"
  /\ wakeState /= "starting"
  /\ Next
  /\ (smcState' /= "running" \/ imageLoaded)
  /\ UNCHANGED newvars

ChannelStepD3 ==
  /\ powerState = "D3"
  /\ Next
  /\ (smcState' /= "running-carried")
  /\ UNCHANGED newvars

ChannelStep == ChannelStepD0 \/ ChannelStepD3

HwSetPowerStateD3 ==
  (* HwSetPowerState (+0x7aa650), passive VideoPort callback: D0 -> D3 enters BACO halt.
     The SMC clock stops, so the SMC must be halted and the image is carried across the halt. *)
  /\ powerState = "D0"
  /\ smcState = "running"
  /\ dpmRequest = "none"
  /\ wakeState = "none"
  /\ powerState' = "D3"
  /\ smcState' = "halted"
  /\ wakeState' = "none"
  /\ wakeFailed' = FALSE
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 wakeWaits, imageLoaded, dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
                 currSclkIndex, currMclkIndex, dpmTargetLevel, dpmTargetSclkIndex,
                 dpmTargetMclkIndex, dpmFirmwareDone>>

HwSetPowerStateD0 ==
  (* HwSetPowerState (+0x7aa650), passive call: D3 -> D0 does BACO exit, clock on returns the
     carried firmware to running-carried; the firmware start below must reach running or fail. *)
  /\ powerState = "D3"
  /\ smcState = "halted"
  /\ powerState' = "D0"
  /\ smcState' = "running-carried"
  /\ wakeState' = "starting"
  /\ wakeWaits' = WakeWaitLimit
  /\ wakeFailed' = FALSE
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 imageLoaded, dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
                 currSclkIndex, currMclkIndex, dpmTargetLevel, dpmTargetSclkIndex,
                 dpmTargetMclkIndex, dpmFirmwareDone>>

WakeFirmwareStart ==
  (* The firmware image was carried across BACO halt (imageLoaded): it starts and is running. *)
  /\ wakeState = "starting"
  /\ powerState = "D0"
  /\ smcState = "running-carried"
  /\ imageLoaded
  /\ smcState' = "running"
  /\ wakeState' = "ok"
  /\ wakeFailed' = FALSE
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 powerState, wakeWaits, imageLoaded, dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
                 currSclkIndex, currMclkIndex, dpmTargetLevel, dpmTargetSclkIndex,
                 dpmTargetMclkIndex, dpmFirmwareDone>>

WakeWaitStep ==
  (* No image is loaded to start: the wake polls a bounded number of times and fails loudly. *)
  /\ wakeState = "starting"
  /\ powerState = "D0"
  /\ smcState = "running-carried"
  /\ ~imageLoaded
  /\ \/ (wakeWaits > 0 /\ wakeWaits' = wakeWaits - 1 /\ wakeState' = "starting"
         /\ wakeFailed' = FALSE)
     \/ (wakeWaits = 0 /\ wakeWaits' = 0 /\ wakeState' = "failed" /\ wakeFailed' = TRUE)
  /\ UNCHANGED <<policy, busCount, ring, prodIdx, consIdx, consumerPhase, lastReadFilled,
                 threadState, eventSignaled, isrDone, dpcQueued, dpcDone, fwWait,
                 powerState, smcState, imageLoaded, dpmRequest, dpmOutcome, dpmWaits, dpmLevel,
                 currSclkIndex, currMclkIndex, dpmTargetLevel, dpmTargetSclkIndex,
                 dpmTargetMclkIndex, dpmFirmwareDone>>

DpmForceHigh ==
  (* ForceDPMHighest (0x10e8f8, FUN_0010e8f8): write 0xc0200014 target state boost (level 1,
     sclk index 0 = 1040 MHz, mclk index 0 = 1300 MHz) and wait for the current fields. *)
  /\ powerState = "D0"
  /\ smcState = "running"
  /\ dpmRequest = "none"
  /\ dpmOutcome /= "pending"
  /\ dpmRequest' = "highest"
  /\ dpmOutcome' = "pending"
  /\ dpmWaits' = DpmWaitLimit
  /\ dpmTargetLevel' = 1
  /\ dpmTargetSclkIndex' = 0
  /\ dpmTargetMclkIndex' = 0
  /\ dpmFirmwareDone' = FALSE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
                 dpmLevel, currSclkIndex, currMclkIndex>>

DpmForceLow ==
  (* ForceDPMLowest (0x110104, FUN_00110104): target state idle (level 0, sclk index 2 =
     300 MHz, mclk index 2 = 150 MHz). *)
  /\ powerState = "D0"
  /\ smcState = "running"
  /\ dpmRequest = "none"
  /\ dpmOutcome /= "pending"
  /\ dpmRequest' = "lowest"
  /\ dpmOutcome' = "pending"
  /\ dpmWaits' = DpmWaitLimit
  /\ dpmTargetLevel' = 0
  /\ dpmTargetSclkIndex' = 2
  /\ dpmTargetMclkIndex' = 2
  /\ dpmFirmwareDone' = FALSE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
                 dpmLevel, currSclkIndex, currMclkIndex>>

DpmFirmwareApply ==
  (* The firmware answers only in the running SMC state with the ok response policy. *)
  /\ dpmOutcome = "pending"
  /\ powerState = "D0"
  /\ smcState = "running"
  /\ policy = "ok"
  /\ ~dpmFirmwareDone
  /\ dpmLevel' = dpmTargetLevel
  /\ currSclkIndex' = dpmTargetSclkIndex
  /\ currMclkIndex' = dpmTargetMclkIndex
  /\ dpmFirmwareDone' = TRUE
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
                 dpmRequest, dpmOutcome, dpmWaits,
                 dpmTargetLevel, dpmTargetSclkIndex, dpmTargetMclkIndex>>

DpmWaitPoll ==
  (* The driver reads the current fields: an applied target completes; otherwise the bounded
     wait counts down and records a loud timeout. *)
  /\ dpmOutcome = "pending"
  /\ powerState = "D0"
  /\ (dpmFirmwareDone \/ smcState /= "running" \/ policy /= "ok")
  /\ \/ (dpmFirmwareDone
         /\ dpmLevel = dpmTargetLevel
         /\ currSclkIndex = dpmTargetSclkIndex
         /\ currMclkIndex = dpmTargetMclkIndex
         /\ dpmRequest' = "none"
         /\ dpmOutcome' = "completed"
         /\ dpmWaits' = 0)
     \/ (~dpmFirmwareDone /\ dpmWaits > 0 /\ dpmWaits' = dpmWaits - 1
         /\ dpmRequest' = dpmRequest /\ dpmOutcome' = "pending")
     \/ (~dpmFirmwareDone /\ dpmWaits = 0 /\ dpmWaits' = 0
         /\ dpmRequest' = "none" /\ dpmOutcome' = "timedOut")
  /\ UNCHANGED <<smcState, policy, busCount, ring, prodIdx, consIdx, consumerPhase,
                 lastReadFilled, threadState, eventSignaled, isrDone, dpcQueued, dpcDone,
                 fwWait, powerState, wakeState, wakeWaits, wakeFailed, imageLoaded,
                 dpmLevel, currSclkIndex, currMclkIndex,
                 dpmTargetLevel, dpmTargetSclkIndex, dpmTargetMclkIndex, dpmFirmwareDone>>

HwGetPowerStateRead ==
  (* HwGetPowerState (+0x7aa540), passive VideoPort callback: read the current D-state. *)
  /\ powerState \in {"D0", "D3"}
  /\ UNCHANGED allvars

SleepNext ==
  \/ ChannelStep
  \/ HwSetPowerStateD3 \/ HwSetPowerStateD0 \/ WakeFirmwareStart \/ WakeWaitStep
  \/ HwGetPowerStateRead
  \/ DpmForceHigh \/ DpmForceLow \/ DpmFirmwareApply \/ DpmWaitPoll

(* Fairness covers each resolution step the two properties depend on; the smc_channel ring and
   thread fairness is not needed for them and the stuttering HwGetPowerStateRead is excluded. *)
SleepSpec == SleepInit /\ [][SleepNext]_allvars
  /\ WF_allvars(HwSetPowerStateD0)
  /\ WF_allvars(WakeFirmwareStart \/ WakeWaitStep)
  /\ WF_allvars(DpmFirmwareApply \/ DpmWaitPoll)

SleepTypeOK ==
  /\ TypeOK
  /\ powerState \in {"D0", "D3"}
  /\ wakeState \in {"none", "starting", "ok", "failed"}
  /\ wakeWaits \in 0..WakeWaitLimit
  /\ wakeFailed \in BOOLEAN
  /\ wakeFailed <=> (wakeState = "failed")
  /\ imageLoaded \in BOOLEAN
  /\ (smcState = "running") => imageLoaded
  /\ dpmRequest \in {"none", "highest", "lowest"}
  /\ dpmOutcome \in {"none", "pending", "completed", "timedOut"}
  /\ (dpmRequest /= "none") <=> (dpmOutcome = "pending")
  /\ dpmWaits \in 0..DpmWaitLimit
  /\ dpmLevel \in 0..1
  /\ currSclkIndex \in {0, 2}
  /\ currMclkIndex \in {0, 2}
  /\ dpmTargetLevel \in 0..1
  /\ dpmTargetSclkIndex \in {0, 2}
  /\ dpmTargetMclkIndex \in {0, 2}
  /\ dpmFirmwareDone \in BOOLEAN

SleepCoherence ==
  /\ (powerState = "D3") => (smcState = "halted" /\ wakeState = "none" /\ dpmRequest = "none")
  /\ (wakeState = "starting") => (powerState = "D0" /\ smcState = "running-carried")
  /\ (wakeState = "ok") => (powerState = "D0")
  /\ wakeFailed => (powerState = "D0" /\ smcState = "running-carried")
  /\ (dpmLevel = 0) => (currSclkIndex = 2 /\ currMclkIndex = 2)
  /\ (dpmLevel = 1) => (currSclkIndex = 0 /\ currMclkIndex = 0)
  /\ (dpmOutcome = "completed") =>
       (dpmLevel = dpmTargetLevel /\ currSclkIndex = dpmTargetSclkIndex
        /\ currMclkIndex = dpmTargetMclkIndex)

SleepWakeMatched ==
  (powerState = "D3") ~>
    (powerState = "D0" /\ ((smcState = "running" /\ wakeState = "ok") \/ wakeFailed))

DpmCompletes ==
  (dpmRequest /= "none") ~>
    (dpmRequest = "none" /\ (dpmOutcome = "completed" \/ dpmOutcome = "timedOut"))
====
