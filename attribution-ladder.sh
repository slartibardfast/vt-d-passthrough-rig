#!/usr/bin/env bash
# Run the registered attribution ladder, one boot at a time, in the committed order.
#
# Terms come from plan/0012/attribution-row.md and its committed order file: arms bare/r1/r2/r3/
# superset, 80 boots, ending powerdown, one guest at a time, inside the window, sensor guard armed.
# A row is done when its run directory exists and `attribution-row-judge.py` grades it PASS or HANG
# with the guard armed. An INVALID or UNJUDGED run is re-run (parked under work/runs/invalid-<date>/
# first), and directories already parked there are not judged rows. A skipped row does not consume
# the invocation's quota.
#
# The guard is armed once the guest has had time to bring the SMC clock on (the guard refuses a
# halted SMC by design, so starting it at t=0 would make every boot refuse). It is stopped when the
# boot ends.
#
# Usage: attribution-ladder.sh [N] [--dry-run]
#        N is the number of rows to run this invocation (default: all remaining).
#        Environment: ATTR_ORDER, ATTR_EVIDENCE, ATTR_RUNS, ATTR_CHANNELS, ATTR_GOLDEN, ATTR_PYTHON;
#        ATTR_SMC_TRACE=1 gives every row --smc-trace; ATTR_DISPLAY_PACKAGE=<dir> with
#        ATTR_DISPLAY_INF=<inf> places the display package in every row's overlay. ATTR_NO_DEBUG=1 boots
#        without the kernel debugger, so without the debugger log. DUMP_AT_HOLD passes through to the launcher.
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ORDER=${ATTR_ORDER:-$RIG/../../../plan/0012-xp-miniport-start-hang/attribution-order.tsv}
EVID=${ATTR_EVIDENCE:-$RIG/work/evidence/attribution-20261215}
RUNS=${ATTR_RUNS:-$RIG/work/runs}
CHANNELS=${ATTR_CHANNELS:-$RIG/work/channels}
GOLDEN=${ATTR_GOLDEN:-$RIG/work/goldens/os.qcow2}
PY=${ATTR_PYTHON:-$RIG/venv/bin/python}
JUDGE="$RIG/attribution-row-judge.py"
GUARD="$RIG/sensor-guard.py"
N=${1:-999}
DRY=""
[ "${2:-}" = "--dry-run" ] && DRY=1
if [ -n "${ATTR_DISPLAY_PACKAGE:-}" ] && [ -z "${ATTR_DISPLAY_INF:-}" ]; then
  printf 'ATTR_DISPLAY_PACKAGE needs ATTR_DISPLAY_INF: the INF names the files and where they go\n' >&2
  exit 2
fi
DISPLAY_ARGS=()
[ -z "${ATTR_DISPLAY_PACKAGE:-}" ] || \
  DISPLAY_ARGS=(--display-package "$ATTR_DISPLAY_PACKAGE" --display-inf "$ATTR_DISPLAY_INF")
[ -z "${ATTR_NO_DEBUG:-}" ] || DISPLAY_ARGS+=(--no-debug-switch)   # SPTD does not start under a kernel debugger

in_window() {
  [ -z "${WINDOW_OPENED_BY:-}" ] || return 0   # the owner's word, kept in run.json by the launcher
  h=$(date -u +%H | sed 's/^0//')
  # window 12:00-06:15 UTC: open when the hour is >= 12 or the time is before 06:15
  if [ "$h" -ge 12 ]; then return 0; fi
  m=$(date -u +%M | sed 's/^0//')
  if [ "$h" -lt 6 ] || { [ "$h" -eq 6 ] && [ "$m" -lt 15 ]; }; then return 0; fi
  return 1
}

row_outcome() {
  local dir=$1 guard_log=$2
  # A sealed run is judged from its sealed copy; an unsealed recorded row only through the
  # explicit legacy flag, which the verdict names. A run the ladder marked UNSEALED after a
  # failed seal is NOT a recorded row: it is refused by the judge, never read live
  # (plan/0013#evidence-sealed-at-guest-end).
  local legacy=""
  if [ ! -d "$dir/sealed" ] && [ ! -f "$dir/UNSEALED" ]; then legacy="--legacy"; fi
  "$PY" "$JUDGE" "$dir" --guard-log "$guard_log" $legacy 2>/dev/null | \
    "$PY" -c 'import json,sys
try: print(json.load(sys.stdin).get("outcome","UNJUDGED"))
except Exception: print("UNJUDGED")' 2>/dev/null || printf 'UNJUDGED\n'
}

run_row() {
  local row=$1 arm=$2 inarm=$3
  local name="attr-r${row}-${arm}"
  local guard_log="$EVID/row-$row.guard.log"
  local existing
  existing=$(ls -d "$RUNS/${name}-"* 2>/dev/null | head -1)
  if [ -n "$existing" ] && [ -d "$existing" ]; then
    local verdict
    verdict=$(row_outcome "$existing" "$guard_log")
    if [ "$verdict" = "PASS" ] || [ "$verdict" = "HANG" ]; then
      printf 'skip row %s (%s): %s graded %s\n' "$row" "$arm" "$existing" "$verdict"
      return 100
    fi
    printf 'row %s (%s): existing %s graded %s; re-running it\n' \
      "$row" "$arm" "$existing" "$verdict"
    if [ -z "$DRY" ]; then
      local inv="$RUNS/invalid-$(date -u +%Y%m%d)"
      mkdir -p "$inv"
      mv "$existing" "$inv/"
      if [ -f "$guard_log" ]; then mv "$guard_log" "$inv/row-$row.guard.log"; fi
    fi
  fi
  printf 'row %s: arm %s (#%s)%s%s\n' "$row" "$arm" "$inarm" "${ATTR_SMC_TRACE:+ --smc-trace}" \
      "${DISPLAY_ARGS[*]:+ ${DISPLAY_ARGS[*]}}"
  [ -n "$DRY" ] && return 0

  # One guard log per boot: a stale one must not lend its `armed:` line to a new boot.
  if [ -f "$guard_log" ]; then
    mv "$guard_log" "$guard_log.$(date -u +%Y%m%dT%H%M%SZ).prev"
  fi
  local guard_pid=""
  "$RIG/run-experiment.sh" --golden "$GOLDEN" --channel "$CHANNELS/arm-$arm.img" \
      --name "$name" --hold "${ATTR_HOLD:-480}" --end powerdown \
      ${ATTR_SMC_TRACE:+--smc-trace} "${DISPLAY_ARGS[@]}" > "$EVID/row-$row.log" 2>&1 &
  local boot=$!

  # The guard refuses a halted SMC by design (a clock-off pair read is not guaranteed), so it is
  # re-armed until the driver brings the clock on, and stopped once it fires a threshold. A single
  # attempt at 150 s ran one boot unguarded - that is why this is a loop.
  guard_loop() {
    while kill -0 "$boot" 2>/dev/null; do
      MON="$RIG/mon.sock" sudo -n python3 "$GUARD" --interval 1 --power-limit 216 \
          >> "$guard_log" 2>&1
      rc=$?
      [ "$rc" -eq 1 ] && return 0            # a threshold fired and acted; do not re-arm
      sleep 10
    done
  }
  # The guard loop runs in its own process group (set -m gives each background job one), so the
  # boot-end signal can reach the whole group. The `sudo -n python3 sensor-guard.py` child is
  # root-owned, so the group TERM is repeated through `sudo -n kill`; a non-root signal cannot
  # reach it. `kill "$guard_pid"` alone signalled only the subshell and the guard child kept
  # appending to the log after the guest ended - rows 15 and 48, call/0056, and
  # plan/0013#the-guard-dies-with-its-boot. The group signal fires only when the guard's group
  # differs from the ladder's own, so a lost set -m can never group-kill the ladder itself.
  set -m
  guard_loop &
  guard_pid=$!
  wait "$boot"
  local code=$?
  local guard_pgid my_pgid
  guard_pgid=$(ps -o pgid= -p "$guard_pid" 2>/dev/null | tr -d ' ')
  my_pgid=$(ps -o pgid= -p "$$" | tr -d ' ')
  if [ -n "$guard_pgid" ] && [ "$guard_pgid" != "$my_pgid" ]; then
    kill -TERM -- "-$guard_pgid" 2>/dev/null
    sudo -n kill -TERM -- "-$guard_pgid" 2>/dev/null
    sleep 2
    kill -KILL -- "-$guard_pgid" 2>/dev/null
    sudo -n kill -KILL -- "-$guard_pgid" 2>/dev/null
  fi
  kill "$guard_pid" 2>/dev/null
  # Seal the run at guest end, the guard log first: the judge reads only the sealed copy, so the
  # bytes it grades are frozen before the row returns (plan/0013#evidence-sealed-at-guest-end).
  local run_dir
  run_dir=$(ls -dt "$RUNS/$name-"* 2>/dev/null | head -1)
  if [ -n "$run_dir" ] && [ -d "$run_dir" ]; then
    local seal_args=("$run_dir")
    [ -f "$guard_log" ] && seal_args+=(--guard-log "$guard_log")
    [ -f "$EVID/row-$row.log" ] && seal_args+=(--extra "$EVID/row-$row.log")
    if ! "$PY" "$RIG/seal_evidence.py" "${seal_args[@]}" >/dev/null; then
      printf 'row %s: sealing the run failed; marked UNSEALED so the judge refuses it\n' "$row" >&2
      touch "$run_dir/UNSEALED"
    fi
  fi
  printf 'row %s done (launcher exit %s)\n' "$row" "$code"
  return $code
}

count=0
while IFS=$'\t' read -r row arm inarm; do
  [ "$row" = "row" ] && continue
  [ -z "${row:-}" ] && continue
  [ "$count" -ge "$N" ] && break
  while ! in_window; do
    printf 'outside the window; waiting 10 minutes\n'
    [ -n "$DRY" ] && break
    sleep 600
  done
  run_row "$row" "$arm" "$inarm"
  rc=$?
  [ "$rc" -eq 100 ] && continue          # a skipped row is not a run
  count=$((count + 1))
done < "$ORDER"
printf 'ran %s row(s)\n' "$count"
