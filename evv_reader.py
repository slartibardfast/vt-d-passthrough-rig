#!/usr/bin/env python3
"""evv_reader.py - the EVV lookup inside the driver's own leakage reader (call/0065).

FUN_00108bdc runs on the constructor for family 0x78, right before the consumer that asserts at
cislands_hwmgr.c[6696]. It clears the vddc and vddci counts, reads a leakage id, and looks each
voltage up in a revision 2 profiling table. This card's ROM carries revision 3.1, where the ids
0xFF01..0xFF08 are answered by ATOM command 0x50 (GetVoltageInfo) in EVV mode, per id and at the
sclk the dependency table pairs with it. Win7's PP_AtomCtrl_GetVoltageEVV makes the same call.

The replacement body starts after the two clears and keeps the prologue, frame and epilogue, so
the function's unwind data still holds. It runs, in C terms:

    for (id = 0xff01; id <= 0xff08; id++) {
        i = index of the entry whose value is id in hwmgr->vddc_on_sclk, else continue;
        ps = { type: 1 (VDDC), mode: 9 (EVV), id, sclk: entry[i].clk };
        if (PECI_ExecuteBiosCmdTable(hwmgr->peci, 0x50, &ps) != 1) continue;
        if (ps.mv is 0 or above 1999) continue;
        append { id, ps.mv } to the vddc table;
    }
"""
import struct

BODY_VA, END_VA = 0x108C03, 0x108CBF     # after `mov word [rbx+0x39a],0` .. after `ret`
ATOM_EXEC = 0xD5AE0                      # PECI_ExecuteBiosCmdTable: 1 on success


def build():
    code, labels, fix8 = bytearray(), {}, []

    def emit(hexbytes):
        code.extend(bytes.fromhex(hexbytes))

    def jump(op, label):
        code.append(op)
        fix8.append((len(code), label))
        code.append(0)

    # rbx = private struct, rbp = hwmgr, from the kept prologue
    emit("be01ff0000")                   # mov esi, 0xff01
    labels["id"] = len(code)
    emit("488b5568")                     # mov rdx, [rbp+0x68]
    emit("4885d2")                       # test rdx, rdx
    jump(0x74, "done")                   # jz done
    emit("8b0a")                         # mov ecx, [rdx]            entry count
    labels["scan"] = len(code)
    emit("ffc9")                         # dec ecx
    jump(0x78, "next")                   # js next                   id not in the table
    emit("3974ca08")                     # cmp [rdx+rcx*8+8], esi
    jump(0x75, "scan")                   # jne scan
    emit("8b44ca04")                     # mov eax, [rdx+rcx*8+4]    sclk, 10 kHz
    emit("89442424")                     # mov [rsp+0x24], eax
    emit("66c74424200109")               # mov word [rsp+0x20], 0x0901
    emit("6689742422")                   # mov [rsp+0x22], si
    emit("488b4d40")                     # mov rcx, [rbp+0x40]
    emit("ba50000000")                   # mov edx, 0x50
    emit("4c8d442420")                   # lea r8, [rsp+0x20]
    code.append(0xE8)                    # call PECI_ExecuteBiosCmdTable
    code.extend(struct.pack("<i", ATOM_EXEC - (BODY_VA + len(code) + 4)))
    emit("83f801")                       # cmp eax, 1
    jump(0x75, "next")                   # jne next
    emit("0fb74c2420")                   # movzx ecx, word [rsp+0x20]
    emit("8d41ff")                       # lea eax, [rcx-1]
    emit("3dcf070000")                   # cmp eax, 1999
    jump(0x73, "next")                   # jae next                  0 and >1999
    emit("0fb78378030000")               # movzx eax, word [rbx+0x378]
    emit("66898c438a030000")             # mov [rbx+rax*2+0x38a], cx
    emit("6689b4437a030000")             # mov [rbx+rax*2+0x37a], si
    emit("66ff8378030000")               # inc word [rbx+0x378]
    labels["next"] = len(code)
    emit("ffc6")                         # inc esi
    emit("81fe08ff0000")                 # cmp esi, 0xff08
    jump(0x76, "id")                     # jbe id
    labels["done"] = len(code)
    emit("b801000000")                   # mov eax, 1
    emit("4883c438")                     # add rsp, 0x38
    emit("5f5e5d5bc3")                   # pop rdi, rsi, rbp, rbx; ret
    for at, label in fix8:
        code[at] = struct.pack("<b", labels[label] - (at + 1))[0]
    room = END_VA - BODY_VA
    assert len(code) <= room, (len(code), room)
    return bytes(code) + b"\xcc" * (room - len(code))


if __name__ == "__main__":
    print(build().hex())
