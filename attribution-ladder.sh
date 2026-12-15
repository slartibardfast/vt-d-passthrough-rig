#!/usr/bin/env bash
# Run the registered attribution ladder, one boot at a time, in the committed order.
#
# Terms come from plan/0012/attribution-row.md and its committed order file: arms bare/r1/r2/r3/
# superset, 80 boots, ending powerdown, one guest at a time, inside the window, sensor guard armed.
# A row whose run directory already exists is skipped, so a restart continues rather than repeats.
#
# The guard is armed once the guest has had time to bring the SMC clock on (the guard refuses a
# halted SMC by design, so starting it at t=0 would make every boot refuse). It is stopped when the
# boot ends.
#
# Usage: attribution-ladder.sh [N] [--dry-run]
#        N is the number of rows to run this invocation (default: all remaining).
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ORDER="$RIG/../../../plan/0012-xp-miniport-start-hang/attribution-order.tsv"
EVID="$RIG/work/evidence/attribution-20261215"
GOLDEN="$RIG/work/goldens/os.qcow2"
GUARD="$RIG/sensor-guard.py"
N=${1:-999}
DRY=""
[ "${2:-}" = "--dry-run" ] && DRY=1

in_window() {
  h=$(date -u +%H | sed 's/^0//')
  # window 12:00-06:15 UTC: open when the hour is >= 12 or the time is before 06:15
  if [ "$h" -ge 12 ]; then return 0; fi
  m=$(date -u +%M | sed 's/^0//')
  if [ "$h" -lt 6 ] || { [ "$h" -eq 6 ] && [ "$m" -lt 15 ]; }; then return 0; fi
  return 1
}

run_row() {
  local row=$1 arm=$2 inarm=$3
  local name="attr-r${row}-${arm}"
  local existing
  existing=$(ls -d "$RIG/work/runs/${name}-"* 2>/dev/null | head -1)
  if [ -n "$existing" ]; then
    printf 'skip row %s (%s): %s exists\n' "$row" "$arm" "$existing"
    return 100
  fi
  printf 'row %s: arm %s (#%s)\n' "$row" "$arm" "$inarm"
  [ -n "$DRY" ] && return 0

  local guard_pid=""
  "$RIG/run-experiment.sh" --golden "$GOLDEN" --channel "$RIG/work/channels/arm-$arm.img" \
      --name "$name" --hold 480 --end powerdown > "$EVID/row-$row.log" 2>&1 &
  local boot=$!

  # The guard refuses a halted SMC by design (a clock-off pair read is not guaranteed), so it is
  # re-armed until the driver brings the clock on, and stopped once it fires a threshold. A single
  # attempt at 150 s ran one boot unguarded - that is why this is a loop.
  guard_loop() {
    while kill -0 "$boot" 2>/dev/null; do
      MON="$RIG/mon.sock" sudo -n python3 "$GUARD" --interval 1 --power-limit 216 \
          >> "$EVID/row-$row.guard.log" 2>&1
      rc=$?
      [ "$rc" -eq 1 ] && return 0            # a threshold fired and acted; do not re-arm
      sleep 10
    done
  }
  guard_loop &
  guard_pid=$!
  wait "$boot"
  local code=$?
  kill "$guard_pid" 2>/dev/null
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
