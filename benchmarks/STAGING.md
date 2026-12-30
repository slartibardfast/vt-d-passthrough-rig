# Using the downloaded benchmark assets (plan/0012)

This file tells a fresh agent how to take the two commercial benchmark binaries from
download to a judged run: FEAR's built-in performance test and 3DMark06, at the peer's
settings (FEAR 1024x768 max; 3DMark06 1280x1024, no AA; plan/0004). The assets and
their provenance live in `work/benchmarks/installers/` under the rig worktree
`software/vt-d-passthrough-rig/main/` (never the ignored root `rig` symlink). Read
`PROVENANCE.txt` and `INSTALL-KEYS.txt` there before anything else. Every command below
is quoted whole. Every step names its check. If a check fails, stop and ask dc; do not
fetch a different version of anything.

## The gates

- Staging anything onto a golden or a channel is an image write. It stops for dc's word
  (benchmarks/README.md). The installers are already downloaded and verified; nothing
  here writes an image until that word is recorded.
- Every guest starts through `./run-experiment.sh`, never by hand, and boots run in the
  window 12:00 to 06:15 UTC only. One guest at a time.
- The launcher's `BENCH` disk is snapshot-discarded: the guest reads what the image
  carried at boot, and QEMU throws the writes away. Nothing installed there survives.
- The fixed retail executables (`FEAR Fixed Retail Executables.7z`) are demoted: FEAR's
  SecuROM disc check is emulated with DAEMON Tools 3.47, not skipped. Do not use them
  unless dc calls for a fallback.

## Steps

1. Verify the assets against `PROVENANCE.txt`:
   `cd software/vt-d-passthrough-rig/main/work/benchmarks/installers && sha256sum daemon347.exe 3DMark06_v121_installer.exe fear_update_en_100-107_108.exe 'F.E.A.R. - First Encounter Assault Recon (USA).zip'`
   Check: every digest equals the `sha256 (local)` line in `PROVENANCE.txt`.
2. Unzip the retail DVD image:
   `unzip -d work/benchmarks/installers/dvd 'work/benchmarks/installers/F.E.A.R. - First Encounter Assault Recon (USA).zip'`
   Check: the unzip names one disc image file (ISO or MDF). Note which; DAEMON Tools
   mounts either.
3. Carry the installers and the DVD image into the guest on a ride-along FAT image
   passed as `BENCH`. Build it the rig's own way, the loop-mount pattern of
   `build-answer-floppy.sh` at FAT32 size, as root, machine off:
   ```
   dd if=/dev/zero of=bench-ridealong.img bs=1M count=8192 status=none
   mkfs.fat -F 32 -n BENCH bench-ridealong.img
   sudo mkdir -p /mnt/bench && sudo mount -o loop bench-ridealong.img /mnt/bench
   sudo cp daemon347.exe 3DMark06_v121_installer.exe fear_update_en_100-107_108.exe /mnt/bench/
   sudo cp dvd/*/'<the disc image named above>' /mnt/bench/
   sudo sync && sudo umount /mnt/bench
   ```
   Check: `PRINT_ONLY=1 BENCH="$PWD/bench-ridealong.img" ./run-driver.sh` prints an argv
   that carries the BENCH drive and never boots. The guest's own letter for that drive is
   read off the boot, not guessed here.
4. Boot once for the install session, on dc's word, and work in the guest: install
   `daemon347.exe`, enable its SecuROM emulation, mount the disc image, then install FEAR
   to the BENCH disk with the key from `INSTALL-KEYS.txt`, run
   `fear_update_en_100-107_108.exe` to reach 1.08, and install
   `3DMark06_v121_installer.exe` with its published key. Two open measurements live in
   this step and are named, not hidden: whether DAEMON Tools 3.47's driver loads on
   Windows XP x64 at all, and whether its SecuROM emulation satisfies this DVD. If
   either fails, stop and ask dc.
   Check: from the guest, FEAR starts to its menu off the mounted disc, and both
   installed executables run.
5. Set the workload settings in the guest before the judged run: FEAR at 1024x768, max
   settings; 3DMark06 at 1280x1024, no AA. Check: both games remember the values.
6. Land the two installed trees on the driver volume at exactly the paths the runner
   requires: `bench\fear\FEAR.exe` and `bench\3dmark06\3DMark06.exe`. This is an image
   write on a channel: it stops for dc's word, and it goes through
   `stage-install-channel.sh [os-disk-image] [driver-image]`'s bench mapping, never by
   hand-mounting a shared image. Check: after staging, `bench\run-benchmarks.bat`,
   `bench\fear\FEAR.exe` and `bench\3dmark06\3DMark06.exe` all exist on the driver
   volume, and `benchmarks/binaries.tsv` carries their sha256 in place of the
   `not-in-rig` rows.
7. Run the judged boot through `./run-experiment.sh` inside the window. The startup hook
   finds the driver volume and starts `bench\run-benchmarks.bat` itself; results land in
   `bench-results.txt` on the volume and raw output in `bench-logs\`.
   Check: the series ends with `bench-done` and names every benchmark `ran` or `missing`,
   never silently absent.
8. Judge the run:
   `python3 benchmarks/bench-judge.py --results <run>/bench-results.txt --logs <run>/bench-logs/`
   The judge exits 0 only when every expected benchmark parsed; a benchmark that exited 0
   without a parsable figure is a failure, not a score. Check: exit 0. Record the receipt
   with `host-lifecycle tasks --record`, never by hand, and append a `MEMORY.md` entry.

## What is deliberately not in this file

The rig has no documented interactive path into the guest for a long install (long
sendkey is recorded as failing silently). If the install session needs one, stop and ask
dc before improvising an input channel. The parsers for the 3DMark06 and FEAR figures
are pinned to synthetic fixtures until the first real logs confirm them; the first real
run is therefore also a parser confirmation, and any mismatch is a finding to record,
not a script to fix in place.
