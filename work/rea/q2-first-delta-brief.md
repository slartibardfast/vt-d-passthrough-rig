# Q2's first delta: the Hawaii case in our powertune select

## The site, pinned

`PhwCIslands_InitializePowerTuneDefaults` (`FUN_0012a73c`, VA `0x12A73C`, file `0x119D3C`):

```
8b 41 04            MOV EAX, [RCX+4]          ; the DID the XPDM record carries
48 8b 71 48         MOV RSI, [RCX+0x48]       ; the hwmgr private
2d 40 66 00 00      SUB EAX, 0x6640           ; switch on DID - 0x6640
...                 JE/DEC chain for 0x6640, 0x6641, 0x6650, 0x6651, 0x6658, 0x665c, 0x665d
                    default: store the Bonaire table, assert Unknown C.I. Device ID [209]
```

Our card's DID `0x67B0` is not in the chain (`tests/test_powertune_select_premise.py` pins both the
`SUB EAX,0x6640` shape and the absence of every Hawaii DID).

## What the delta needs

Two pieces, and neither exists in our image:

1. **The Hawaii table constants.** Win7 selects them by DID - `0x67B0/0x67B8`, `0x67B1/0x67BA`,
   `0x67B9/0x67BE` - from `0x3374C0`, `0x337510`, `0x337560`. Our equivalent structs are absent
   ("four ci_pt_defaults structs absent from our select chain"). The values must come from the
   **radeon oracle** (`ci_pt_defaults` for Hawaii), the same way the peer-site translations were
   done, and be carried as our own family tables - not copied from `atikmdag`.
2. **A select case.** The chain is a difference switch with no spare slot, so the case is a small
   inserted stub: read `[rcx+4]`, compare against the three Hawaii DID pairs, store the
   corresponding table pointer at `[priv+0x15c8]`, then jump to the label after the select
   (`0x12A7E3`) instead of the assert path. `graft.py`'s `add-section` carries the stub; a 5-byte
   entry patch redirects the function to it.

## Why it is not cut yet

The stub can be written and *executed* without an assembler - unicorn is the harness's tool, so the
stub's bytes are testable against a fake hwmgr before they are ever grafted. The missing input is
the table's contents: cutting the stub before the radeon `ci_pt_defaults` Hawaii values are
extracted would put a pointer to a guessed table into the driver, which is the transposition this
project forbids. So the order is: extract the oracle values, pin them, write and emulate the stub,
then the manifest, then `emulation-gate.py`.
