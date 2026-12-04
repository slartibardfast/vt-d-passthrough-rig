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
python3 fake-hawaii-sysroot.py "$DEST/mirror-live" >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/scope-guard" --toggle >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/mirror-scope" --toggle >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/stopped" --smc-stopped >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/rom" --smc-rom >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/unposted" --unposted >/dev/null
python3 fake-hawaii-sysroot.py "$DEST/index-dead" --smc-index-dead >/dev/null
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
run mirror-live mirror-reset mirror-reset
run mirror-scope mirror-scope-refused mirror-reset
run stopped mirror-reset-skipped mirror-reset
run dead mirror-probe-dead    mirror-probe
run live softreset            softreset
run live baco                 baco
run live baco-exit            baco --baco-action exit
run live fresh                snap --regs "$R"
run live pre                  snap --regs "$R" --mark
run live post                 snap --regs "$R"
run live unmark               unmark --regs "$R" --pre "$DEST/pre.json"
step() {   # step <tree> <name>: the pre-start step against one fake shape, exit recorded
  local tree=$1 name=$2 code=0
  ./pre-start-reset.sh --sysfs-root "$DEST/$tree" --log "$DEST/pre-start.jsonl" \
    --suspend-cmd true >"$DEST/$name.out" 2>&1 || code=$?
  printf '%-26s exit %d\n' "$name" "$code" | tee -a "$DEST/exits.txt"
}

# The completion witness on the fake: mark, act with the 1 ms poll, unmark. The fake card never clears a
# sentinel by itself, so the honest reading here is a bounded poll that reports its own timeout, which is
# the shape a stuck real run would show.
python3 -I hawaii_cfg_reset.py snap --mark --regs "$R" --sysfs-root "$DEST/live" --out "$DEST/marked.json" >/dev/null 2>&1
run live reset-completed   reset --scope gfx --regs "$R" --complete SCRATCH_REG0 --complete-ms 120
python3 -I hawaii_cfg_reset.py unmark --pre "$DEST/marked.json" --regs "$R" --sysfs-root "$DEST/live" --out "$DEST/unmarked.json" >/dev/null 2>&1

step live       step-live
step stopped    step-stopped
step rom        step-rom
step unposted   step-unposted
step index-dead step-index-dead

python3 -I hawaii_cfg_reset.py diff --fresh "$DEST/fresh.json" --dirty "$DEST/pre.json" \
  --after "$DEST/post.json" --label dryrun-diff --out "$DEST/diff.json" >/dev/null 2>"$DEST/diff.stderr"
printf '%-26s exit 0\n' diff | tee -a "$DEST/exits.txt"

# the executor primitives, and the card shapes each of them is for
run unposted probe-unposted        probe
run unposted reset-unposted        reset
run rom reset-rom-skipped          reset
run rom reset-rom-forced           reset --force
run stopped reset-clock-off       reset --force --allow-clock-off
run scope-guard reset-scope-refused reset --rst-mode set
run stopped smc-start-stopped      smc-start --ms 20
run live smc-start-live            smc-start --ms 20
run index-dead smc-start-dead-idx  smc-start --ms 20
run index-dead pc-trace-dead-idx   pc-trace --ms 20
run live pc-trace                  pc-trace --ms 20
# each of these rows asks the gfx scope's guard, so each gets a card that has not been
# run by the row before it: the flat tree remembers an SMC halt, and v2.5 refuses on a
# halted clock instead of skipping
for tree in rst-clear rst-set mc-stop-alone mc-stop traced; do
  python3 fake-hawaii-sysroot.py "$DEST/$tree" >/dev/null
done
run traced reset-pc-trace            reset --pc-trace --poll-ms 20
run rst-clear reset-rst-mode-clear   reset --rst-mode clear
run rst-set reset-rst-mode-set       reset --rst-mode set
run mc-stop reset-mc-stop            reset --quiesce --mc-stop
run mc-stop-alone reset-mc-stop-alone reset --mc-stop
run live reset-rst-mode-full         reset --scope full --rst-mode clear
run live softreset-two-bits        softreset --srbm-extra 0x8100

# the wide snap: tier 2 read, marked, restored, and judged apart from tier 1
run live fresh-wide                snap --regs "$R" --tier2
run live pre-wide                  snap --regs "$R" --mark --tier2
run live post-wide                 snap --regs "$R" --tier2
run live unmark-wide               unmark --regs "$R" --pre "$DEST/pre-wide.json"
python3 -I hawaii_cfg_reset.py diff --fresh "$DEST/fresh-wide.json" --dirty "$DEST/pre-wide.json" \
  --after "$DEST/post-wide.json" --label dryrun-diff-wide --out "$DEST/diff-wide.json" \
  >/dev/null 2>"$DEST/diff-wide.stderr"
printf '%-26s exit 0\n' diff-wide | tee -a "$DEST/exits.txt"

run dead probe-dead           probe
run dead reset-gfx-dead       reset
run dead reset-full-dead      reset --scope full
run dead softreset-dead       softreset
run dead baco-dead            baco
run gone probe-gone           probe
run held reset-held           reset

sha256sum "$DEST"/*.json "$DEST"/*.jsonl "$DEST"/step-*.out "$DEST"/*.csv "$DEST"/*.stderr \
  "$DEST"/exits.txt hawaii_cfg_reset.py pre-start-reset.sh run-linux-reference.sh \
  fake-hawaii-sysroot.py regs-hawaii.json tests/test_hawaii_cfg_reset.py \
  tests/test_pre_start_reset.py dryrun-reset-tool.sh > "$DEST/SHA256SUMS"
echo "evidence: $DEST ($(wc -l < "$DEST/SHA256SUMS") hashes)"
