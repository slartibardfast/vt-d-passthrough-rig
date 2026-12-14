#!/usr/bin/env python3
"""emulation-gate.py - the offline pre-check every boot runs
(plan/0012#the-emulation-gate-before-every-boot).

Given one candidate image, run the functions the graft touches through the emulation
harness and refuse the candidate if any of them fails to execute as recorded. The gate
is deliberately not Q1's judge - whether the image IS the ucode belongs to
`smc-load-verdict.py` - so its checks hold for the unpatched base and for any candidate:

  guard-reject   the family guard executes to its reject (RAX = 2) on a tag below the
                 low bound; a corrupted guard faults or returns something else;
  guard-accept   with an in-bound tag, the same guard reaches the pre-check call with the
                 image table in RDX (0xA32 in the argument);
  smc-copy       `CIslands_UploadSMCFirmware` writes exactly the source region its own
                 descriptor names, dword for dword, and returns 1.

A failure is evidence, not a verdict about the card: it means the candidate must not be
booted until the patch is understood.

Usage: emulation-gate.py <candidate-image>
       Status 0 when every check holds, 1 when any check fails, 2 on an input error.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emulate

GUARD_ENTRY_FILE = 0xFEEB4       # push rbx
GUARD_PRECHECK_CALL_FILE = 0xFEECE
IMAGE_BASE_ARG = 0xA32
DESCRIPTOR_FILE = 0x339D10       # count, ?, load address, size, source; VA 0x34BF10
SOURCE_REGION_FILE = 0x319F20    # where the descriptor's source pointer lands
UPLOADER = 0x12BB30              # CIslands_UploadSMCFirmware
READ_ACCESSOR = 0x0E8358         # PHM_ReadRegister
WRITE_ACCESSOR = 0x0E83B0        # PHM_WriteRegister


class Refused(Exception):
    pass


def _hwmgr(h, family):
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(64))
    h.write_bytes(addr + 8, family.to_bytes(4, "little"))
    return addr


def check_guard_reject(image):
    h = emulate.Harness(image)
    h.bind_imports()
    r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, 0x13))
    if r["reason"] != "returned":
        raise Refused("the guard did not return (%s)" % r["reason"])
    if r["regs"]["RAX"] != 2:
        raise Refused("the guard returned %#x on a below-bound tag, expected 2" % r["regs"]["RAX"])


def check_guard_accept(image):
    h = emulate.Harness(image)
    h.bind_imports()
    call = h.va_of_file(GUARD_PRECHECK_CALL_FILE)
    r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, 0x20), stop_at=(call,))
    if r["reason"] != "stopped_at":
        raise Refused("the accept path did not reach the pre-check call")
    if r["regs"]["RDX"] != IMAGE_BASE_ARG:
        raise Refused("the pre-check argument is %#x, expected %#x"
                      % (r["regs"]["RDX"], IMAGE_BASE_ARG))


def check_smc_copy(image):
    h = emulate.Harness(image, smc_bus=emulate.SMCBus())
    written = []

    def read_reg(regs):
        import unicorn.x86_const as xc
        return h.smc_bus.regfile.get(regs.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF, 0)

    def write_reg(regs):
        import unicorn.x86_const as xc
        addr = regs.reg_read(xc.UC_X86_REG_RDX) & 0xFFFFFFFF
        value = regs.reg_read(xc.UC_X86_REG_R8) & 0xFFFFFFFF
        h.smc_bus.regfile[addr] = value
        written.append((addr, value))
        return 0

    h.stub_function(READ_ACCESSOR, read_reg)
    h.stub_function(WRITE_ACCESSOR, write_reg)

    desc = h.va_of_file(DESCRIPTOR_FILE)
    if desc != 0x34BF10:
        raise Refused("the descriptor did not map to VA 0x34bf10 (got %#x)" % desc)
    size = int.from_bytes(h.uc.mem_read(desc + 0xC, 4), "little")
    if not 0 < size <= 0x40000:
        raise Refused("the descriptor names an implausible size %#x" % size)
    src = h.va_of_file(SOURCE_REGION_FILE)
    expected = bytes(h.uc.mem_read(src, size))

    hwmgr = emulate.SCRATCH_BASE
    h.write_bytes(hwmgr, bytes(0x1000))
    h.write_bytes(hwmgr + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x2000))
    desc_scratch = emulate.SCRATCH_BASE + 0x4000
    h.write_bytes(desc_scratch, struct.pack("<IIIII", 1, 0, 0, size, src))

    r = h.call_function(UPLOADER, rcx=hwmgr, rdx=desc_scratch, r8=0x40000,
                        instruction_cap=2000000)
    if r["reason"] != "returned":
        raise Refused("the uploader did not return (%s)" % r["reason"])
    if r["regs"]["RAX"] != 1:
        raise Refused("the uploader returned %#x, expected 1" % r["regs"]["RAX"])
    stream = b"".join(struct.pack(">I", v) for (a, v) in written if a == 0x81)
    if len(stream) != size:
        raise Refused("the uploader wrote %d bytes, the descriptor names %d"
                      % (len(stream), size))
    if stream != expected:
        first = next(i for i in range(size) if stream[i] != expected[i])
        raise Refused("the copy differs from the descriptor's source at byte %#x" % first)


CHECKS = (
    ("guard-reject", check_guard_reject),
    ("guard-accept", check_guard_accept),
    ("smc-copy", check_smc_copy),
)


def main(argv):
    if len(argv) != 2:
        print("usage: emulation-gate.py <candidate-image>", file=sys.stderr)
        return 2
    path = argv[1]
    if not os.path.isfile(path):
        print("input error: %s is not a file" % path, file=sys.stderr)
        return 2
    image = open(path, "rb").read()
    failed = 0
    for name, check in CHECKS:
        try:
            check(image)
        except Refused as e:
            failed += 1
            print("FAILED   %-13s %s" % (name, e))
        except Exception as e:                       # an emulation fault is a refusal
            failed += 1
            print("FAILED   %-13s %s: %s" % (name, type(e).__name__, e))
        else:
            print("ok       %s" % name)
    if failed:
        print("REFUSED  %s (%d of %d checks failed)" % (path, failed, len(CHECKS)))
        return 1
    print("PASS     %s (%d checks)" % (path, len(CHECKS)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
