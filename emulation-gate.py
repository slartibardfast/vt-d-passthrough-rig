#!/usr/bin/env python3
"""emulation-gate.py - the offline pre-check every boot runs
(plan/0012#the-emulation-gate-before-every-boot).

Given one candidate image, run the functions the graft touches through the emulation
harness and refuse the candidate if any of them fails to execute as recorded. The gate
is deliberately not Q1's judge - whether the image IS the ucode belongs to
`smc-load-verdict.py` - so its checks hold for the unpatched base and for any candidate:

  pe-headers     the PE section table and optional header are structurally sound: every
                 section has non-zero Characteristics, a CNT_CODE section carries
                 MEM_EXECUTE, SizeOfImage covers every section, and the section table
                 fits inside SizeOfHeaders. This models the loader's header semantics,
                 not page protections: the unicorn harness maps every section the same
                 way, so the loader's reading of the header is checked here. (Measured
                 2026-12-15: a section with zero Characteristics was mapped
                 non-executable and faulted with bugcheck 0x50 parameter 8.)
  guard-reject   the family guard executes to its reject (RAX = 2) on a tag below the
                 low bound; a corrupted guard faults or returns something else;
  guard-accept   with an in-bound tag, the same guard reaches the pre-check call with the
                 image table in RDX (0xA32 in the argument);
  smc-copy       `CIslands_UploadSMCFirmware` writes exactly the source region its own
                 descriptor names, dword for dword, and returns 1.
  chip-routing   the SMC upload guard admits exactly the revisions of the chip whose image the
                 candidate carries, and the MC task reaches its upload only with the register pairs
                 and microcode of the chip it runs on (call/0064, call/0067). hwmgr+8 is the
                 ASIC revision: [0x14,0x28) Bonaire, [0x28,0x3C) Hawaii.
  powertune-select
                 when the powertune select is patched (the site starts with the far jmp), the
                 select runs for the card's DID 0x67B0 through the after-select block without
                 faulting. (Measured 2026-12-15: the stub jumped to the after-select label
                 without setting RBX, and `btrl [rbx+0x1f0]` faulted with 0xc0000005.)

A failure is evidence, not a verdict about the card: it means the candidate must not be
booted until the patch is understood.

Usage: emulation-gate.py <candidate-image>
       Status 0 when every check holds, 1 when any check fails, 2 on an input error.
"""
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emulate
import slot_container

GUARD_ENTRY_FILE = 0xFEEB4       # push rbx
GUARD_PRECHECK_CALL_FILE = 0xFEECE
MC_LOW_BOUND_FILE = 0xFEEBD      # the MC guard's low bound immediate
MC_UPLOAD_CALL = 0x10F91D        # the MC microcode writer's call
SMC_GUARD, SMC_CALL, SMC_FAIL = 0x10B105, 0x10B122, 0x10B12E
REVISIONS = {"bonaire": range(0x14, 0x28), "hawaii": range(0x28, 0x3C)}
# The MC task's data, pairs then microcode, by digest. Hawaii's is the Win7 14.4 driver's own record.
MC_DATA = {"a91cf94c9a7bb4dda4de4f4fb5b0a1aeb7c859520e458ecddce9f70d96521262": "bonaire",
           "58e0efb35a6ff0072ec20160d44b7036d00aa635b08c2e9fc9687ce7904ee5c3": "hawaii"}
REVISION_PROBES = (0x13, 0x14, 0x27, 0x28, 0x3B, 0x3C, 0x50, 0x78)
IMAGE_BASE_ARG = 0xA32
DESCRIPTOR_FILE = 0x339D10       # count, ?, load address, size, source; VA 0x34BF10
SOURCE_REGION_FILE = 0x319F20    # where the descriptor's source pointer lands
UPLOADER = 0x12BB30              # CIslands_UploadSMCFirmware
PT_ENTRY_FILE = 0x119D3C         # PhwCIslands_InitializePowerTuneDefaults
PT_SITE_FILE = 0x119D4F          # the select's `sub eax,0x6640`, patched to the far jmp
PT_AFTER_END_FILE = 0x119E13     # the instruction after the after-label's six btrls
READ_ACCESSOR = 0x0E8358         # PHM_ReadRegister
WRITE_ACCESSOR = 0x0E83B0        # PHM_WriteRegister


class Refused(Exception):
    pass


def _hwmgr(h, family):
    addr = emulate.SCRATCH_BASE
    h.write_bytes(addr, bytes(64))
    h.write_bytes(addr + 8, family.to_bytes(4, "little"))
    return addr


CNT_CODE = 0x00000020
MEM_EXECUTE = 0x20000000


def check_pe_headers(image):
    """The section header fields the loader reads, and the image's coverage of them."""
    if len(image) < 0x40:
        raise Refused("the file is too short to carry a DOS header")
    pe = struct.unpack_from("<I", image, 0x3C)[0]
    if pe + 24 > len(image) or image[pe:pe + 4] != b"PE\0\0":
        raise Refused("no PE header at %#x" % pe)
    nsec = struct.unpack_from("<H", image, pe + 6)[0]
    sizeopt = struct.unpack_from("<H", image, pe + 20)[0]
    opt = pe + 24
    if opt + sizeopt > len(image) or struct.unpack_from("<H", image, opt)[0] != 0x20B:
        raise Refused("the optional header is not PE32+")
    size_of_image = struct.unpack_from("<I", image, opt + 56)[0]
    size_of_headers = struct.unpack_from("<I", image, opt + 60)[0]
    table_end = opt + sizeopt + 40 * nsec
    if table_end > size_of_headers:
        raise Refused("the section table ends at %#x, past SizeOfHeaders %#x"
                      % (table_end, size_of_headers))
    if table_end > len(image):
        raise Refused("the section table ends past the end of the file")
    for i in range(nsec):
        h = opt + sizeopt + 40 * i
        name = image[h:h + 8].rstrip(b"\0").decode("ascii", "replace")
        vsz, va, rsz, _ro, _pr, _pl, _nr, _nl, chars = struct.unpack_from("<IIIIIIHHI", image, h + 8)
        if chars == 0:
            raise Refused("section %s has zero Characteristics" % name)
        if (chars & CNT_CODE) and not (chars & MEM_EXECUTE):
            raise Refused("code section %s carries CNT_CODE without MEM_EXECUTE" % name)
        end = va + max(vsz, rsz)
        if end > size_of_image:
            raise Refused("section %s ends at %#x, past SizeOfImage %#x"
                          % (name, end, size_of_image))


def check_guard_reject(image):
    h = emulate.Harness(image)
    h.bind_imports()
    r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, 0x13))
    if r["reason"] != "returned":
        raise Refused("the guard did not return (%s)" % r["reason"])
    if r["regs"]["RAX"] != 2:
        raise Refused("the guard returned %#x on a below-bound tag, expected 2" % r["regs"]["RAX"])


def smc_image(image):
    size = struct.unpack_from("<I", image, DESCRIPTOR_FILE + 0xC)[0]
    return image[SOURCE_REGION_FILE:SOURCE_REGION_FILE + size]


def check_guard_accept(image):
    h = emulate.Harness(image)
    h.bind_imports()
    call = h.va_of_file(GUARD_PRECHECK_CALL_FILE)
    # Bonaire's 0x20 on an unrouted image; Hawaii's 0x28 once the low bound has moved.
    tag = max(0x20, image[MC_LOW_BOUND_FILE])
    r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, tag), stop_at=(call,))
    if r["reason"] != "stopped_at":
        raise Refused("the accept path did not reach the pre-check call")
    if r["regs"]["RDX"] != IMAGE_BASE_ARG:
        raise Refused("the pre-check argument is %#x, expected %#x"
                      % (r["regs"]["RDX"], IMAGE_BASE_ARG))


def mc_data_chip(h, rsp):
    """Whose data the MC microcode writer is about to be handed: its stack arguments."""
    pairs, n_pairs, code, n_words = struct.unpack("<QI4xQI", bytes(h.uc.mem_read(rsp + 0x20, 28)))
    if not (0 < n_pairs <= 0x100 and 0 < n_words <= 0x4000):
        return None
    data = bytes(h.uc.mem_read(pairs, n_pairs * 8) + h.uc.mem_read(code, n_words * 4))
    return MC_DATA.get(hashlib.sha256(data).hexdigest())


def check_chip_routing(image):
    import unicorn.x86_const as xc
    chip = slot_container.chip_of(smc_image(image))
    if chip not in REVISIONS:
        raise Refused("the SMC image names no chip this driver routes (%s)" % chip)
    for rev in REVISION_PROBES:
        h = emulate.Harness(image)
        h.bind_imports()
        a = _hwmgr(h, rev)
        h.uc.reg_write(xc.UC_X86_REG_RBX, a)
        h.uc.reg_write(xc.UC_X86_REG_RDI, a)
        r = h.call_function(SMC_GUARD, stop_at=(SMC_CALL, SMC_FAIL))
        if r["reason"] != "stopped_at":
            raise Refused("the SMC upload guard did not decide on revision %#x" % rev)
        admitted = h.uc.reg_read(xc.UC_X86_REG_RIP) == SMC_CALL
        if admitted != (rev in REVISIONS[chip]):
            raise Refused("the SMC guard %s revision %#x while the image is %s's"
                          % ("admits" if admitted else "rejects", rev, chip))
        h = emulate.Harness(image)
        h.bind_imports()
        h.stub_function(READ_ACCESSOR, lambda regs: 0)       # the controller is not running
        r = h.call_function(h.va_of_file(GUARD_ENTRY_FILE), rcx=_hwmgr(h, rev),
                            stop_at=(MC_UPLOAD_CALL,))
        if r["reason"] == "stopped_at":
            mc_chip = mc_data_chip(h, r["regs"]["RSP"])
            if mc_chip is None or rev not in REVISIONS[mc_chip]:
                raise Refused("the MC task would write %s microcode to revision %#x"
                              % (mc_chip + "'s" if mc_chip else "unrecognised", rev))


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


def check_powertune_select(image):
    """The patched powertune select must execute through the after-select block for DID 0x67B0."""
    if image[PT_SITE_FILE] != 0xE9:
        return                                       # the select is not patched on this candidate
    h = emulate.Harness(image)
    h.bind_imports()
    H = emulate.SCRATCH_BASE
    h.write_bytes(H, bytes(0x1000))
    h.write_bytes(H + 0x40, struct.pack("<Q", emulate.SCRATCH_BASE + 0x800))
    h.write_bytes(H + 0x48, struct.pack("<Q", emulate.SCRATCH_BASE + 0x1000))
    h.write_bytes(H + 4, struct.pack("<I", 0x67B0))
    r = h.call_function(h.va_of_file(PT_ENTRY_FILE), rcx=H,
                        stop_at=(h.va_of_file(PT_AFTER_END_FILE),))
    if r["reason"] != "stopped_at":
        raise Refused("the select did not reach the after-select block (%s)" % r["reason"])


CHECKS = (
    ("pe-headers", check_pe_headers),
    ("powertune-select", check_powertune_select),
    ("guard-reject", check_guard_reject),
    ("guard-accept", check_guard_accept),
    ("chip-routing", check_chip_routing),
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
