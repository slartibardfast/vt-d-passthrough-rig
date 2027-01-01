- Harness v2 (2027-01-01): the block-trace ring and the MEM-FAULT dump added to work/dt55/harness.py
  (sha256 in SHA256SUMS.harness). The DllMain crash chain: the CRT constructors -> the boost singleton
  -> the engine accessor (.text[0]) -> TlsGetValue -> 0 -> the null call into the mapped low page.
  Next cycle: plant the fake engine object via the TLS stubs, then the keygen (the keystream capture
  with the zeros buffer, the crafted plaintext, the serial = the plaintext XOR the keystream, the
  text encoding per FUN_10054870's decode - still to decompile).
