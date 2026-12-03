#!/usr/bin/env bash
# Dry-run every mode of hawaii_cfg_reset.py against fake sysfs trees, so that
# no mode is first exercised on the card (plan/0011). The runs go through the
# tool's own --sysfs-root switch, invoked as the runbook invokes it (python3
# -I). Outputs land in an evidence directory under work/, which is ignored,
# with a SHA256SUMS covering the outputs and the sources that produced them.
# tests/test_hawaii_cfg_reset.py asserts the write order of each mode; this
# script shows the reports.
#
# Usage: dryrun-reset-tool.sh [DEST]    (default: work/evidence/depth-<utc>-dryrun)
set -euo pipefail
cd "$(dirname "$0")"
DEST=${1:-work/evidence/depth-$(date -u +%Y%m%dT%H%MZ)-dryrun}
mkdir -p "$DEST"
R=regs-hawaii.json

run() {    # run <tree> <name> <mode and options...>
  local tree=$1 name=$2 code=0
  shift 2
  python3 -I hawaii_cfg_reset.py "$@" --sysfs-root "$DEST/$tree" --label "dryrun-$name" \
    --out "$DEST/$name.json" >/dev/null 2>"$DEST/$name.stderr" || code=$?
  printf '%-26s exit %d\n' "$name" "$code" | tee -a "$DEST/exits.txt"
}

python3 fake-hawaii-sysroot.py "$DEST/live" >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/stopped" --smc-stopped >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/toggle" --toggle >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/dead" --mmio-dead >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/gone" --card-gone >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/held" --holder 4242 >/dev/null

run live probe                probe
run live reset-gfx            reset
run toggle reset-gfx-toggle   reset
run stopped reset-gfx-skipped reset
run stopped reset-gfx-forced  reset --force
run live reset-full           reset --scope full
run live reset-full-quiesce   reset --scope full --quiesce
run live reset-full-smc-halt  reset --scope full --smc-halt
run live mirror-probe         mirror-probe
run live mirror-reset         mirror-reset
run stopped mirror-reset-skipped mirror-reset
run dead mirror-probe-dead    mirror-probe
run live softreset            softreset
run live baco                 baco
run live baco-exit            baco --baco-action exit
run live fresh                snap --regs "$R"
run live pre                  snap --regs "$R" --mark
run live post                 snap --regs "$R"
run live unmark               unmark --regs "$R" --pre "$DEST/pre.json"
python3 -I hawaii_cfg_reset.py diff --fresh "$DEST/fresh.json" --dirty "$DEST/pre.json" \
  --after "$DEST/post.json" --label dryrun-diff --out "$DEST/diff.json" >/dev/null 2>"$DEST/diff.stderr"
printf '%-26s exit 0\n' diff | tee -a "$DEST/exits.txt"

run dead probe-dead           probe
run dead reset-gfx-dead       reset
run dead reset-full-dead      reset --scope full
run dead softreset-dead       softreset
run dead baco-dead            baco
run gone probe-gone           probe
run held reset-held           reset

sha256sum "$DEST"/*.json "$DEST"/*.stderr "$DEST"/exits.txt hawaii_cfg_reset.py \
  fake-hawaii-sysroot.py regs-hawaii.json tests/test_hawaii_cfg_reset.py \
  dryrun-reset-tool.sh > "$DEST/SHA256SUMS"
echo "evidence: $DEST ($(wc -l < "$DEST/SHA256SUMS") hashes)"
