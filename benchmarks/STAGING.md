# Using the downloaded benchmark assets (plan/0012)

How to take 3DMark06 from download to a judged run at the peer's settings (1280x1024, no anti-aliasing). The
assets are in `work/benchmarks/installers/` under the rig worktree. Read `PROVENANCE.txt` there first.
`INSTALL-KEYS.txt` holds the key, which never goes into the repository. If a check fails, stop and ask dc.

## What binds every step

- Every guest starts through `run-experiment.sh`, one at a time, on dc's word.
- The golden and the channels are not written. The programs live on a disk of their own, passed as `BENCH`.
- QEMU throws away what the guest writes to that disk. Results go to the run's copy of the driver volume,
  under `bench-results.txt` and `bench-logs\`.
- The disk is NTFS (dc, 2026-12-30). The driver volume is about 671 MB, too small for the 1.3 GB program folder.

## 3DMark06

1. **Check the installer.** `sha256sum work/benchmarks/installers/3DMark06_v121_installer.exe`
   Check: the digest equals the `sha256 (local)` line in `PROVENANCE.txt`.
2. **Unpack it in a throwaway Wine prefix,** with the answer file `work/benchmarks/staging/3dmark06.iss` at the
   root of the prefix's C drive: `3DMark06_v121_installer.exe /s /f1"C:\3dmark06.iss" /f2"C:\3dmark06.log"`.
   Check: the log says `ResultCode=0` and `C:\Bench\3DMark06\3DMark06.exe` exists.
3. **Add the libraries the golden may lack** beside `3DMark06.exe`: `d3dx9_28.dll`, from
   `Dec2005_d3dx9_28_x86.cab` in Microsoft's June 2010 DirectX redistributable, and `OpenAL32.dll` with
   `wrap_oal.dll`, which the installer put in the prefix's `syswow64`.
4. **Lay out the disk's folder** `bench\`: the runners from `benchmarks/*.bat`, the program as `3dmark06\`,
   `gdi2d-bench.exe` in `gdi2d\`, `drive-3dmark06.exe`, which presses the program's own buttons because the
   Advanced Edition takes no command line, and `3dmark06.reg`, which sets `KeyCode` under
   `Software\Wow6432Node\Futuremark\3DMark06`. Keep the image mode 0400, because it carries the key.
5. **Make the image:** one NTFS partition starting at sector 2048 of an MBR disk.
   Check: `sha256sum -c` over the mounted copy matches the folder.
6. **Check the launch without booting:** `PRINT_ONLY=1 BENCH=<image> ./run-driver.sh` prints a drive line that
   carries the image and `snapshot=on`.
7. **Boot** through `attribution-ladder.sh` with `BENCH` set and `ATTR_HOLD` long enough for the tests.
   The startup hook looks for `bench\run-benchmarks.bat` on every volume for about a minute.
8. **Judge:** `python3 benchmarks/bench-judge.py --results <bench-results.txt> --logs <bench-logs>`. It exits 0
   only when every benchmark in `binaries.tsv` ran and gave a figure, so it exits 1 while FEAR is missing.

`live-watch.py` ends the hold when the workload is finished or stuck. The host must run with `intel_iommu=on,sp_off`,
or `run-experiment.sh` refuses the boot.

## FEAR

dc ruled on 2026-12-31: FEAR runs with a disc emulator of the game's time and the key from dc's jewel case. The
emulator is DAEMON Tools Lite 4.30.4. The fixed executables are not used.

- The game and its 1.08 patch are installed in a throwaway Wine prefix, and the folder sits on `fear.img`. `winlog.exe`
  worked the installer's windows. Delete the prefix afterwards: its link to `/` makes `software --check` walk the machine.
- `run-fear.bat` does one step per boot: the storage driver SPTD, then the emulator, then the game. Keep each step's
  overlay as the next boot's disk, and wait until the drive has written it before the next boot.
- SPTD does not start under a kernel debugger. Boot with `ATTR_NO_DEBUG=1`.
- `run-experiment.sh` reads the card through the one monitor connection for the whole boot. To send keys, stop
  `read-hw-state.py` first.
- The published descriptor of the disc 5 pair declares 2,352 bytes a sector and its MDF holds 2,448. The emulator
  mounts it after the track's subchannel byte is set to 8 and its sector size to 2448.

**Where it stands:** SecuROM refused the ISO (boot 137), the corrected pair, and the pair without its subchannel
(boot 138), with the emulator's default settings. dc then supplied the verified Disc 5 zip (PROVENANCE item 7); the
byte comparison says it is the same dump — its MDF is byte-identical to the collection's MDF and its MDS differs from
the corrected copy only in the two fields already fixed — so the disk now holds the zip's pair with that correction.
Boot 139 sets the emulator's protected-disc options (never touched through 138) and is kept as the next disk; boot 140
mounts the dump with them live. If SecuROM refuses again, the named routes are the item's (Alt) dump, a
period-correct SecuROM-blacklist hiding tool, or dc's own disc in a USB drive. The DVD edition exists here only as the
plain 4.5 GB ISO, which structurally cannot pass SecuROM; no protected DVD dump is on hand.
