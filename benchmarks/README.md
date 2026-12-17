The benchmark harness (plan/0013#the-benchmark-harness), offline parts.

## What is here

- `binaries.tsv` - the list of benchmark binaries with their sources and sha256. The two
  commercial benchmarks (3DMark06, FEAR's built-in test) are not in the repository; their rows
  say so (`not-in-rig`) instead of carrying an invented hash, and the hash is recorded here when
  the binary is supplied and staged. The rig's own GDI 2D benchmark is built from
  `gdi2d-bench.c` by `build-gdi2d-bench.sh`, and its committed binary's sha256 is the manifest's.
- `run-benchmarks.bat`, `run-3dmark06.bat`, `run-fear.bat`, `run-gdi2d.bat` - the unattended
  runner the startup hook launches on the driver volume it already found. Each benchmark runs
  from `bench\<id>\` on that volume; a benchmark whose binary is absent is recorded `missing`,
  never silently skipped. The runner writes the result series to the channel root
  (`bench-results.txt`) and the raw output to `bench-logs\`.
- `gdi2d-bench.c`, `gdi2d-bench.exe`, `build-gdi2d-bench.sh` - the rig's GDI 2D benchmark. It
  measures fills, blits and text through gdi32 on the desktop's own surface and writes one
  fixed-format line. It is built `-nostdlib` with an explicit entry like the desktop witness,
  because a CRT-naming binary is refused by XP x64's loader before main and reads, from inside
  the guest, exactly like a benchmark that never ran.
- `bench-judge.py` - reads the series, parses each raw log for the benchmark's figures, and
  exits 0 only when every expected benchmark parsed.

## The result format the judge reads

```
bench-format=1
bench-run-id=<the run's nonce from runid.txt>
benchmark=3dmark06 status=ran rc=0 log=3dmark06.log
benchmark=fear status=ran rc=0 log=fear.log
benchmark=gdi2d status=missing
bench-done
```

Statuses in the series are `missing` (no binary installed) and `ran` (the binary ran; the exit
code and raw log are named). The judge refines `ran` into `ok`/`failed` by parsing the log, so a
benchmark that exits 0 but writes no parsable figure is still a failure, not a score.

## What is gated

Installing anything onto a golden or a channel is an image write and stops for dc's word;
`stage-install-channel.sh` carries the mappings that put the runner and the rig-built binary on
the volume, but nothing here runs it. The performance reference is dc's decision (plan/0012
replan: proposed Win7 14.4 `atikmdag` on this card, the x32 peer's figures as the floor); the
judge reports figures and does not grade against a reference that has not been decided.
