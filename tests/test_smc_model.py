"""The SMC behaviour model (plan/0013#the-smc-behaviour-model).

smc_model.SMCModel is a drop-in for emulate.SMCBus behind the same BAR5 pairs, with the four
named states (rom, halted, running-carried, running), per-message response policies (ok, fail,
unknown, busy, silent), state transitions cited to radeon's ci_smc.c/cikd.h, and a trace of every
index write, data read and data write carrying the state at the time.

Unit tests per state and per policy; the existing emulation tests pass unchanged with SMCBus and
with the model in its default state.
"""
import hashlib
import os
import struct

import pytest

import emulate
import smc_model

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CANDIDATE = os.path.join(RIG, "work", "candidates", "smc-load.sys")
HSB = os.path.join(RIG, "work", "linux-reference", "hawaii_smc.bin")


def idx_write(m, addr, value):
    m.write(0x200, addr, 4)
    m.write(0x204, value, 4)


def idx_read(m, addr):
    m.write(0x200, addr, 4)
    return m.read(0x204, 4)


def test_state_rom_has_clock_on_pc_below_100_and_flags_clear():
    m = smc_model.SMCModel(state="rom")
    assert m.state == "rom"
    clk = idx_read(m, smc_model.CLOCK_CNTL_0)
    pc = idx_read(m, smc_model.SMC_PC_C)
    assert clk & smc_model.CK_DISABLE == 0
    assert pc < 0x100
    assert idx_read(m, smc_model.FIRMWARE_FLAGS) == 0


def test_state_halted_is_clock_off_pc_zero():
    m = smc_model.SMCModel(state="halted")
    assert m.state == "halted"
    assert idx_read(m, smc_model.CLOCK_CNTL_0) & smc_model.CK_DISABLE
    assert idx_read(m, smc_model.SMC_PC_C) == 0
    assert idx_read(m, smc_model.FIRMWARE_FLAGS) == 0


def test_state_running_carried_is_pc_20100_with_no_image():
    m = smc_model.SMCModel(state="running-carried")
    assert m.state == "running-carried"
    assert m.image_loaded is False
    assert idx_read(m, smc_model.CLOCK_CNTL_0) & smc_model.CK_DISABLE == 0
    assert idx_read(m, smc_model.SMC_PC_C) == 0x20100
    assert idx_read(m, smc_model.FIRMWARE_FLAGS) & smc_model.INTERRUPTS_ENABLED == 0


def test_state_running_has_firmware_flags_bit0_set():
    m = smc_model.SMCModel(state="running")
    assert m.state == "running"
    assert idx_read(m, smc_model.CLOCK_CNTL_0) & smc_model.CK_DISABLE == 0
    assert idx_read(m, smc_model.SMC_PC_C) >= 0x20100
    assert idx_read(m, smc_model.FIRMWARE_FLAGS) & smc_model.INTERRUPTS_ENABLED


def test_transitions_follow_the_syscon_registers():
    m = smc_model.SMCModel(state="rom")
    # release reset with clock on and no image -> running-carried (stall marker)
    idx_write(m, smc_model.RESET_CNTL, 0)
    assert m.state == "running-carried"
    assert idx_read(m, smc_model.SMC_PC_C) == 0x20100
    # stop the clock -> halted: clock off, PC 0
    idx_write(m, smc_model.CLOCK_CNTL_0, smc_model.CK_DISABLE)
    assert m.state == "halted"
    assert idx_read(m, smc_model.SMC_PC_C) == 0
    # start the clock again with reset released and still no image -> running-carried
    idx_write(m, smc_model.CLOCK_CNTL_0, 0)
    assert m.state == "running-carried"
    # load an image and cycle reset -> running with FIRMWARE_FLAGS bit 0 set
    m.load_image(b"\x11\x22\x33\x44" * 4)
    idx_write(m, smc_model.RESET_CNTL, smc_model.RST_REG)
    assert m.state == "rom"
    assert idx_read(m, smc_model.SMC_PC_C) < 0x100
    assert idx_read(m, smc_model.FIRMWARE_FLAGS) == 0
    idx_write(m, smc_model.RESET_CNTL, 0)
    assert m.state == "running"
    assert idx_read(m, smc_model.FIRMWARE_FLAGS) & smc_model.INTERRUPTS_ENABLED
    # stopping the clock from running -> halted
    idx_write(m, smc_model.CLOCK_CNTL_0, smc_model.CK_DISABLE)
    assert m.state == "halted"
    # reset asserted with the clock off keeps rom on release while the clock is off
    idx_write(m, smc_model.RESET_CNTL, smc_model.RST_REG)
    assert m.state == "rom"
    assert idx_read(m, smc_model.CLOCK_CNTL_0) & smc_model.CK_DISABLE


def test_sram_upload_is_big_endian_and_auto_increments():
    m = smc_model.SMCModel(state="rom")
    m.write(smc_model.SLOT_IND_INDEX, 0x20000, 4)
    m.write(smc_model.SLOT_IND_ACCESS_CNTL, smc_model.AUTO_INCREMENT_IND_0, 4)
    m.write(smc_model.SLOT_IND_DATA, 0x04030201, 4)
    m.write(smc_model.SLOT_IND_DATA, 0x08070605, 4)
    assert m.index[0] == 0x20008
    assert idx_read(m, 0x20000) == 0x04030201
    assert idx_read(m, 0x20004) == 0x08070605
    m.load_image(b"\xaa\xbb\xcc\xdd")
    assert idx_read(m, 0x20000) == 0xaabbccdd
    assert m.image_loaded is True


def send_and_read(m, msg, slot=0x94, resp=0x95):
    m.write(slot, msg, 4)
    return m.read(resp, 4)


def test_response_policy_ok():
    m = smc_model.SMCModel(state="running", policy="ok")
    assert send_and_read(m, 0x14) == 1


def test_response_policy_fail():
    m = smc_model.SMCModel(state="running", policy="fail")
    assert send_and_read(m, 0x14) == 0xFF


def test_response_policy_unknown():
    m = smc_model.SMCModel(state="running", policy="unknown")
    assert send_and_read(m, 0x14) == 0xFE


def test_response_policy_busy_returns_zero_for_n_reads_then_a_value():
    m = smc_model.SMCModel(state="running", policy="busy", busy_reads=3)
    m.write(0x94, 0x14, 4)
    reads = [m.read(0x95, 4) for _ in range(5)]
    assert reads == [0, 0, 0, 1, 1]


def test_response_policy_silent_is_zero_forever():
    m = smc_model.SMCModel(state="running", policy="silent")
    m.write(0x94, 0x14, 4)
    assert [m.read(0x95, 4) for _ in range(5)] == [0, 0, 0, 0, 0]


def test_policy_is_chosen_per_message():
    m = smc_model.SMCModel(state="running", policy="ok")
    m.set_policy(0x77, "fail")
    assert send_and_read(m, 0x77) == 0xFF
    assert send_and_read(m, 0x78) == 1


def test_other_message_slot_pairs_behave_the_same():
    m = smc_model.SMCModel(state="running", policy="ok")
    assert send_and_read(m, 0x10, slot=0x8B, resp=0x8C) == 1
    assert send_and_read(m, 0x10, slot=0x83, resp=0x83) == 1
    m.set_policy(0x33, "fail")
    assert send_and_read(m, 0x33, slot=0x8B, resp=0x8C) == 0xFF
    assert send_and_read(m, 0x33, slot=0x83, resp=0x83) == 0xFF


def test_a_stopped_firmware_answers_no_message():
    for state in ("rom", "halted", "running-carried"):
        m = smc_model.SMCModel(state=state, policy="ok")
        assert send_and_read(m, 0x14) == 0, state


def test_trace_logs_index_writes_data_reads_and_writes_with_state():
    m = smc_model.SMCModel(state="running")
    idx_write(m, 0x100, 0xCAFE)
    val = idx_read(m, 0x100)
    assert val == 0xCAFE
    idx_write(m, smc_model.CLOCK_CNTL_0, smc_model.CK_DISABLE)
    assert m.state == "halted"
    kinds = [(t["kind"], t["address"], t["state"]) for t in m.trace]
    assert ("index-write", 0x100, "running") in kinds
    assert ("data-write", 0x100, "running") in kinds
    assert ("data-read", 0x100, "running") in kinds
    # the clock-stop write is logged with the state it arrived in
    assert ("data-write", smc_model.CLOCK_CNTL_0, "running") in kinds
    rows = m.trace_tsv().splitlines()
    assert rows[0] == "kind\tpair\taddress\tvalue\tstate"
    assert len(rows) == len(m.trace) + 1


def test_model_is_a_drop_in_for_smcbus_on_plain_register_traffic():
    plain = emulate.SMCBus()
    model = smc_model.SMCModel()
    script = [(0x200, 0x100), (0x204, 0x1234), (0x208, 0x200), (0x20C, 0xABCD)]
    for off, val in script:
        plain.write(off, val, 4)
        model.write(off, val, 4)
    assert plain.write(0x200, 0x100, 4) is None
    model.write(0x200, 0x100, 4)
    assert plain.read(0x204, 4) == model.read(0x204, 4) == 0x1234
    plain.write(0x208, 0x200, 4)
    model.write(0x208, 0x200, 4)
    assert plain.read(0x20C, 4) == model.read(0x20C, 4) == 0xABCD
    with pytest.raises(emulate.EmulationError):
        model.write(0x200, 1, 2)


def test_existing_upload_emulation_passes_unchanged_with_the_model_default():
    if not (os.path.exists(CANDIDATE) and os.path.exists(HSB)):
        pytest.skip("candidate smc-load.sys or hawaii_smc.bin not present; the copy is not faked")
    img = open(CANDIDATE, "rb").read()
    hsb = open(HSB, "rb").read()
    assert hashlib.sha256(img).hexdigest() == \
        "dc8d2651475a6b3c9c0c0b5845725df1facf9d51c727bfbd42091a70e0179d09"
    assert hashlib.sha256(hsb).hexdigest() == \
        "a281f69e608fe0492458164380729655d86abd34280fe9d1cd35f07f7fb57236"
    size, offset, _load = struct.unpack_from("<III", hsb, 20)
    uc = hsb[offset:offset + size]
    bus = smc_model.SMCModel()   # default state
    h = emulate.Harness(img, smc_bus=bus)
    written = []

    def read_reg(uc_regs):
        import unicorn.x86_const as xc
        return bus.regfile.get(uc_regs.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF, 0)

    def write_reg(uc_regs):
        import unicorn.x86_const as xc
        addr = uc_regs.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF
        val = uc_regs.reg_read(xc.UC_X86_REG_R8) & 0xFFFFFFFF
        bus.regfile[addr] = val
        written.append((addr, val))
        return 0

    h.stub_function(0x0E8358, read_reg)
    h.stub_function(0x0E83B0, write_reg)
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(0x1000))
    desc = emulate.SCRATCH_BASE + 0x4000
    src_va = h.va_of_file(0x319F20)
    h.write_bytes(desc, struct.pack("<IIIII", 1, 0, 0, size, src_va))
    h.write_bytes(addr + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x2000))
    r = h.call_function(0x12BB30, rcx=addr, rdx=desc, r8=0x40000, instruction_cap=2000000)
    assert r["reason"] == "returned", r
    stream = [v for (a, v) in written if a == 0x81]
    blob = b"".join(struct.pack(">I", v) for v in stream)
    assert blob == uc[:len(blob)] and len(blob) == size
