# The divergence map: the XP x64 init contract against Win7's PECI-fed InitInfo (2026-12-14)

Twelve rows in `work/rea/divergence.tsv`, each naming the XP x64 site or value, the XP form, the
Win7 counterpart, the Win7 form, and the idiomatic XP x64 port. This note carries the
understanding the table compresses, per AGENTS.md's guiding principle.

## The XP x64 (XPDM) contract, as it actually is

An XPDM display miniport is handed its device by the video port: `HwFindAdapter` receives the
`VP_DEVICE_DESCRIPTION` and the PCI identity the kernel enumerated (the device and vendor IDs the
bus reported), and `HwInitialize` builds the device extension from it. There is no PECI channel
and no separate ASIC-family query; **the DID the bus reports is the identity the miniport owns**,
and `ati2mtag` maps it through its own device table (records with the DID at `+4` and its own
family tag at `+0`, `0x78` for Hawaii). The miniport's `chip_family` value is that tag — the
PowerPlay library inside it is the library for *its* family numbering, and the 2.254 generation it
carries tops out below Hawaii, which is why the CI guards bracket `[0x14, 0x28)` and reject `0x78`.

## Win7's contract, for contrast

The WDDM driver gets a PECI service from its own device layer; `PECI_SetupInitInfo` asks it for
the ASIC Family ID (selector `0x27`), the ASIC ID and the ASIC Revision, and `PHM_Initialize`
copies that InitInfo into the match record. Its PowerPlay 2.316 numbers families in the SMC-side
enum, so its uploader's bracket opens below `0x14`. Neither the value nor the channel is an XP
concept.

## The idiomatic XP x64 form of the port

- **The family is derived from the DID the video port already supplies**, mapped by our own table
  into a Hawaii family added to our PowerPlay enum. No query bus is introduced.
- **The uploader's bracket is our table's range**, and the image it selects is our table's entry —
  the Hawaii entry points at the repacked ucode; it is not a copied `< 0x14` check.
- **The EVV-equivalent table read is ours**, keyed by our DID/family table, using the accessor our
  driver already has; the leakage patch then reads a filled table and stops asserting.
- **The DID switch's Hawaii case is ours**, its three constants carried as our family tables and
  cross-checked against the radeon oracle.
- **The completion witness is state**, because neither 14.4 driver prints a success line.

What is NOT the plan: cloning the PECI query, copying `< 0x14`, or moving `atikmdag` bytes because
they sit next to a string we recognise. Every row's last column states the XP form; the deltas cut
from this table must hold to it.

## Correction (2026-12-29)

The XP driver does have the PECI query: `PECI_SetupInitInfo` at `0xd9d84` asks for the family, the
ASIC id and the revision, as Win7's does. `chip_family` at `hwmgr+8` in the text above is the
revision, `0x28` on this card, and the `[0x14, 0x28)` guards select Bonaire's firmware. The device
table's `0x78` is the family and lands at `hwmgr+0`. See `smc-load-delta-notes.md`, last section.
