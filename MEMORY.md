- DT 5.5 keygen harness checkpoint (2027-01-01): Unicorn harness at
  software/vt-d-passthrough-rig/main/work/dt55/harness.py (sha256 in work/dt55/SHA256SUMS.harness)
  maps DTCommonRes.dll at its preferred base, stubs every import, and drives the cert machine
  FUN_100591f0 end to end: the level walk runs (levels 1-4 descriptors at DAT_101f10a0+level*0x2c,
  0x2c/entry) and returns the machine's own error code.
- Level table decoded (DTCommonRes .data): levels 1-3 = {id 1/2/3, chain (1,2)}, level 4 = {id 6,
  size 8, chain (1,3)}; cipher table DAT_101f1000 = {id, 0x10, block, 0x1e8} rows. The 16-byte buffer
  FUN_100591f0 receives must EQUAL the entry's first 16 bytes (zeros on levels 1-4) - FUN_100578d0 is a
  plain 16-byte memcmp. FUN_100564b0's hardcoded dwords (0x399c9718/0x45925ab6/0x3a49e38e/0xaa9fe696)
  are the runtime globals at 0x101be8b4-bc, copied into the compare buffer by the straight-line init at
  ~0x1018b726-0x1018b926 (unanalyzed).
- Blocker: the cipher dispatch (FUN_10058e70 mode 2) walks function pointers the DLL's own
  initialization fixes up; the harness must run that init before FUN_100591f0, then invert: craft the
  plaintext cert (TRUE magic + CRC32 + the level field), encrypt via FUN_10058d80, read the serial off
  the ciphertext. DllMain emulation crashed in the CRT initializer table (the .data virtual tail beyond
  the raw data is zeros in the file) - the init needs the loader's import fixups emulated properly.
