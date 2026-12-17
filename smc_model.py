#!/usr/bin/env python3
"""smc_model.py - a scriptable SMC behind the same BAR5 pairs as SMCBus.

In the XP x64 XPDM miniport (ati2mtag) the PowerPlay layer reaches the SMU7 firmware through the
SMC indirect pair and the SMU register slots (mmSMC_IND_INDEX/PECI slot 0x80, mmSMC_IND_DATA
slot 0x81, mmSMC_IND_ACCESS_CNTL 0x90, mmSMC_MESSAGE_0 0x94, mmSMC_RESP_0 0x95; see
plan/0013#the-register-access-census). The CIK aperture aliases SMC_IND_INDEX_0 / SMC_IND_DATA_0
at 0x200/0x204 are the BAR5 pair SMCBus models. This model sits behind the same read(offset, size)
/ write(offset, value, size) interface as emulate.SMCBus, keeps the same pair layout at
0x200..0x21c, and adds the SMU's own state.

States (named as the record names them):

  rom              boot ROM: clock on (CLOCK_CNTL_0 bit 0 clear), PC below 0x100, flags 0
  halted           after a BACO halt: clock off (CK_DISABLE set), PC 0
  running-carried  executing from SRAM at 0x20100 with no image loaded (the stall marker):
                   clock on, PC 0x20100, FIRMWARE_FLAGS bit 0 clear
  running          an image is loaded and started: clock on, PC >= 0x20100, FIRMWARE_FLAGS
                   bit 0 (INTERRUPTS_ENABLED) set

The transitions follow radeon's ci_smc.c and cikd.h:

  * reset asserted, SMC_SYSCON_RESET_CNTL |= RST_REG (bit 0): ci_reset_smc, ci_smc.c:122-127;
    RST_REG is cikd.h:73, the register cikd.h:72.  -> rom (PC 0, flags 0)
  * reset released, RST_REG cleared: ci_start_smc, ci_smc.c:114-120.  With the clock on the SMC
    starts at the firmware entry 0x20100 (ci_is_smc_running, ci_smc.c:155-163, uses
    `0x20100 <= pc_c`): -> running when an image is loaded, else running-carried.
  * clock stopped, CLOCK_CNTL_0 |= CK_DISABLE (bit 0): ci_stop_smc_clock, ci_smc.c:137-144;
    CK_DISABLE is cikd.h:75, the register cikd.h:74.  -> halted (clock off, PC 0)
  * clock started, CK_DISABLE cleared: ci_start_smc_clock, ci_smc.c:146-153.  With reset released:
    -> running (image loaded) or running-carried; with reset asserted: -> rom.
  * an upload writes SRAM from 0x20000 (ci_load_smc_ucode, ci_smc.c:186+; SMC SRAM is big-endian)
    and sets the image-loaded flag; the start transition above picks the state.
  * FIRMWARE_FLAGS (cikd.h:55) carries INTERRUPTS_ENABLED (bit 0, cikd.h:56), set only while
    running.  SMC_PC_C is cikd.h:82; SMC_SYSCON_MISC_CNTL is cikd.h:78.
  * AUTO_INCREMENT_IND_0 (SMC_IND_ACCESS_CNTL bit 0, cikd.h:426) advances the indirect index by 4
    after each data access, which is how ci_load_smc_ucode streams the image.

Message slots (the census's slots): 0x94 SMC_MESSAGE_0 -> 0x95 SMC_RESP_0, 0x8b -> 0x8c, and
0x83 (its own response slot). A write to the message slot selects the response policy for that
message id (the written value); a read of the response slot returns it:

  ok       1 (PPSMC_Result_OK)
  fail     0xff
  unknown  0xfe
  busy     0 for busy_reads reads, then the busy_final value (default ok)
  silent   0 forever

A policy is chosen per message id (set_policy(msg, policy)), with a default for the rest.  The
policy answers only in the running state; in rom, halted and running-carried the response slot
stays 0 (no firmware answers).

Every index write, data read and data write is logged in self.trace as a dict (kind, pair,
address, value, state), the state being the model's state when the access arrives; trace_tsv()
renders the same rows for the trace-diff task.
"""
import struct

import emulate

RESET_CNTL = 0x80000000        # cikd.h:72
CLOCK_CNTL_0 = 0x80000004      # cikd.h:74
MISC_CNTL = 0x80000010         # cikd.h:78
SMC_PC_C = 0x80000370          # cikd.h:82
FIRMWARE_FLAGS = 0x3F800       # cikd.h:55
RST_REG = 1 << 0              # cikd.h:73
CK_DISABLE = 1 << 0           # cikd.h:75
INTERRUPTS_ENABLED = 1 << 0   # cikd.h:56
AUTO_INCREMENT_IND_0 = 1 << 0  # cikd.h:426
SRAM_BASE = 0x20000
ENTRY = 0x20100               # firmware entry; ci_smc.c:160 and smc-header-map.md
SMC_MESSAGE_0 = 0x94
SMC_RESP_0 = 0x95
PROFILE_INDEX = 0xC0200014     # cikd.h:115 TARGET_AND_CURRENT_PROFILE_INDEX
SLOT_IND_INDEX = 0x80
SLOT_IND_DATA = 0x81
SLOT_IND_ACCESS_CNTL = 0x90
# message slot -> response slot
MESSAGE_SLOTS = {SMC_MESSAGE_0: SMC_RESP_0, 0x8B: 0x8C, 0x83: 0x83}
RESPONSE_SLOTS = {SMC_RESP_0: SMC_MESSAGE_0, 0x8C: 0x8B, 0x83: 0x83}
# CIK aperture aliases (cikd.h:422-433) of the same registers
APERTURE_ALIAS = {
    0x200: SLOT_IND_INDEX, 0x204: SLOT_IND_DATA,
    0x240: SLOT_IND_ACCESS_CNTL, 0x250: SMC_MESSAGE_0, 0x254: SMC_RESP_0,
}
POLICY_VALUES = {"ok": 1, "fail": 0xFF, "unknown": 0xFE, "silent": 0}
STATES = ("rom", "halted", "running-carried", "running")
POLICIES = ("ok", "fail", "unknown", "busy", "silent")


class SMCModel(emulate.SMCBus):
    """The scriptable SMC; drop-in for emulate.SMCBus."""

    def __init__(self, state="running", image=None, policy="ok", busy_reads=3,
                 busy_final="ok"):
        super().__init__()
        if state not in STATES:
            raise ValueError("unknown SMC state %r" % (state,))
        if policy not in POLICIES:
            raise ValueError("unknown SMC policy %r" % (policy,))
        self.state = state
        self.default_policy = policy
        self.policies = {}          # message id -> policy
        self.busy_reads = busy_reads
        self.busy_final = busy_final
        self.image_loaded = (state == "running")
        self.auto_increment = False
        self.trace = []
        self._pending = {}          # response slot -> [remaining_reads, final_value]
        self._flags = INTERRUPTS_ENABLED if state == "running" else 0
        self._pc = {"rom": 0x20, "halted": 0}.get(state, ENTRY)
        self.regfile[CLOCK_CNTL_0] = CK_DISABLE if state == "halted" else 0
        self.regfile[RESET_CNTL] = 0
        self._install_state_regs()
        if image is not None:
            self.load_image(image)

    # -- state helpers --------------------------------------------------------
    def set_policy(self, message_id, policy):
        if policy not in POLICIES:
            raise ValueError("unknown SMC policy %r" % (policy,))
        self.policies[message_id] = policy

    def set_dpm_profile(self, level=0, sclk_index=0, mclk_index=0):
        """Set the current profile index fields (cikd.h:115-121, smu_7_0_1_sh_mask.h:4473-4480)."""
        if not 0 <= level <= 0xF or not 0 <= mclk_index <= 0xF or not 0 <= sclk_index <= 0x1F:
            raise ValueError("profile index field out of range")
        word = ((level & 0xF) << 4) | ((mclk_index & 0xF) << 8) | ((sclk_index & 0x1F) << 16)
        self.regfile[PROFILE_INDEX] = word
        return word

    def load_image(self, data, start=SRAM_BASE):
        """Load a firmware image (bytes) into SMC SRAM; words are big-endian (ci_smc.c:66)."""
        self.image_loaded = True
        self.regfile[start] = 0
        for i in range(0, len(data) - (len(data) % 4), 4):
            be = struct.unpack_from(">I", data, i)[0]
            self.regfile[start + i] = be
        return len(data)

    def _clock_on(self):
        return (self.regfile.get(CLOCK_CNTL_0, 0) & CK_DISABLE) == 0

    def _reset_asserted(self):
        return (self.regfile.get(RESET_CNTL, 0) & RST_REG) != 0

    def _install_state_regs(self):
        self.regfile[FIRMWARE_FLAGS] = self._flags
        self.regfile[SMC_PC_C] = self._pc

    def _enter(self, state):
        self.state = state
        if state == "rom":
            self._flags = 0
            self._pc = 0x20
        elif state == "halted":
            self._flags = 0
            self._pc = 0
        elif state == "running-carried":
            self._flags = 0
            self._pc = ENTRY
        elif state == "running":
            self._flags = INTERRUPTS_ENABLED
            self._pc = ENTRY
        self._install_state_regs()

    def set_state(self, state):
        if state not in STATES:
            raise ValueError("unknown SMC state %r" % (state,))
        if state == "halted":
            self.regfile[CLOCK_CNTL_0] = self.regfile.get(CLOCK_CNTL_0, 0) | CK_DISABLE
        else:
            self.regfile[CLOCK_CNTL_0] = self.regfile.get(CLOCK_CNTL_0, 0) & ~CK_DISABLE
            self.regfile[RESET_CNTL] = self.regfile.get(RESET_CNTL, 0) & ~RST_REG
        if state == "rom":
            self.image_loaded = False
        if state == "running":
            self.image_loaded = True
        self._pending.clear()
        self._enter(state)
        return self.state

    # -- logging --------------------------------------------------------------
    def _log(self, kind, pair, address, value, state):
        self.trace.append({"kind": kind, "pair": pair, "address": address,
                           "value": value, "state": state})

    def trace_tsv(self):
        out = ["kind\tpair\taddress\tvalue\tstate"]
        for t in self.trace:
            out.append("%s\t%d\t0x%x\t0x%x\t%s" % (
                t["kind"], t["pair"], t["address"], t["value"], t["state"]))
        return "\n".join(out) + "\n"

    # -- register access ------------------------------------------------------
    def _canon(self, offset):
        """Map an aperture/slot offset to its canonical slot, or None for a legacy pair/data."""
        if offset in APERTURE_ALIAS:
            return APERTURE_ALIAS[offset]
        if offset in (SLOT_IND_INDEX, SLOT_IND_DATA, SLOT_IND_ACCESS_CNTL,
                      SMC_MESSAGE_0, SMC_RESP_0, 0x8B, 0x8C, 0x83):
            return offset
        return None

    def _response_value(self, resp_slot):
        """The response slot value; busy counts reads down to its final value."""
        pend = self._pending.get(resp_slot)
        if pend is None:
            return self.regfile.get(resp_slot, 0)
        remaining, final = pend
        if remaining > 0:
            pend[0] = remaining - 1
            return 0
        self.regfile[resp_slot] = final
        return final

    def _message_write(self, slot, msg_id, pair):
        self.regfile[slot] = 0 if slot == 0x83 else msg_id
        resp_slot = MESSAGE_SLOTS[slot]
        self._pending.pop(resp_slot, None)
        if self.state != "running":
            self.regfile[resp_slot] = 0
            return
        policy = self.policies.get(msg_id, self.default_policy)
        if policy == "busy":
            final = POLICY_VALUES.get(self.busy_final, 1)
            self._pending[resp_slot] = [self.busy_reads, final]
            self.regfile[resp_slot] = 0
        else:
            self.regfile[resp_slot] = POLICY_VALUES[policy]

    def _data_read(self, addr, pair):
        state = self.state
        if addr == FIRMWARE_FLAGS:
            value = self._flags
        elif addr in RESPONSE_SLOTS:
            value = self._response_value(addr)
        else:
            value = self.regfile.get(addr, 0)
        self._log("data-read", pair, addr, value, state)
        self.reads.append((pair, addr))
        return value

    def _data_write(self, addr, value, pair):
        state = self.state
        self._log("data-write", pair, addr, value, state)
        if addr in MESSAGE_SLOTS:
            self._message_write(addr, value, pair)
            self.writes.append((pair, addr, value))
            return
        self.regfile[addr] = value
        self.writes.append((pair, addr, value))
        if addr == RESET_CNTL:
            if value & RST_REG:
                self._enter("rom")
            elif self._clock_on():
                self._enter("running" if self.image_loaded else "running-carried")
        elif addr == CLOCK_CNTL_0:
            if value & CK_DISABLE:
                self._enter("halted")
            elif self._reset_asserted():
                self._enter("rom")
            else:
                self._enter("running" if self.image_loaded else "running-carried")
        elif addr == SMC_PC_C:
            self._pc = value
        elif addr == FIRMWARE_FLAGS:
            self._flags = value
        elif addr >= SRAM_BASE:
            self.image_loaded = True

    def write(self, offset, value, size):
        if size != 4:
            raise emulate.EmulationError("smc bus: only dword writes are modelled")
        value &= 0xFFFFFFFF
        canon = self._canon(offset)
        if canon is not None:
            if canon == SLOT_IND_INDEX:
                self.index[0] = value
                self._log("index-write", 0, value, value, self.state)
            elif canon == SLOT_IND_DATA:
                addr = self.index[0]
                self._data_write(addr, value, 0)
                if self.auto_increment:
                    self.index[0] = (addr + 4) & 0xFFFFFFFF
            elif canon == SLOT_IND_ACCESS_CNTL:
                self.auto_increment = bool(value & AUTO_INCREMENT_IND_0)
                self.regfile[canon] = value
            elif canon in MESSAGE_SLOTS:
                self._data_write(canon, value, 0)
            else:
                self.regfile[canon] = value
            return
        p = self._pair_of(offset)
        if p is None:
            self.regfile[offset] = value
            return
        pair, half = p
        if half == 0:
            self.index[pair] = value
            self._log("index-write", pair, value, value, self.state)
        else:
            addr = self.index[pair]
            self._data_write(addr, value, pair)
            if self.auto_increment and pair == 0:
                self.index[pair] = (addr + 4) & 0xFFFFFFFF

    def read(self, offset, size):
        if size != 4:
            raise emulate.EmulationError("smc bus: only dword reads are modelled")
        canon = self._canon(offset)
        if canon is not None:
            if canon == SLOT_IND_INDEX:
                return self.index[0]
            if canon == SLOT_IND_DATA:
                return self._data_read(self.index[0], 0)
            if canon == SLOT_IND_ACCESS_CNTL:
                return self.regfile.get(canon, 0)
            if canon in RESPONSE_SLOTS:
                return self._data_read(canon, 0)
            return self.regfile.get(canon, 0)
        p = self._pair_of(offset)
        if p is None:
            return self.regfile.get(offset, 0)
        pair, half = p
        if half == 0:
            return self.index[pair]
        return self._data_read(self.index[pair], pair)
