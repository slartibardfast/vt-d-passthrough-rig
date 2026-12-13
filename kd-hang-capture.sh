#!/usr/bin/env bash
# The kd command set's hang capture (plan/0012): at a hung target, in the launcher's window
# between the break-in packet and the memory dump, restart kd.exe with a -c command script
# and wait for its exit.
#
# The attached kd.exe's reads stalled long before the hang (its stdin is a console, not the
# FIFO), so the capture kills it first and relaunches one kd.exe whose -c routes the commands
# and whose trailing quit releases the target for the launcher's stop. Measured on
# kd-cycle-03: a hand-launched dance raced the launcher's kd cleanup; this belongs to the
# launcher's own branch.
set -uo pipefail

RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
KDOUT=${KD_OUT:?}     # the run's kd-hang capture file
KDPREFIX=${WINEPREFIX:-$RIG/wineprefix}

# Exactly one kd.exe owns COM1 at a time (wineserver's serial exclusivity).
for p in $(pgrep -f "dtw.kd.exe" 2>/dev/null); do
  kill "$p" 2>/dev/null || true
done
for p in $(pgrep -f "$RIG/kdrun.sh" 2>/dev/null); do
  kill "$p" 2>/dev/null || true
done
sleep 2

setsid nohup env WINEPREFIX="$KDPREFIX" KDOUT="$KDOUT" \
  "$RIG/kdrun.sh" -b -c '!running -ti; !process 0 7; !stacks 2 ati2mtag; !stacks 2 videoprt; !stacks 2 mouhid; !devnode 0 1; !locks; !dpcs; !timer; !ready; q' \
  >/dev/null 2>&1 < /dev/null &

# The commands run against the held target; kd.exe quits after the script, or the window
# ends here no later than the launcher's own dump+stop steps.
for _ in $(seq 1 120); do
  sleep 1
  pgrep -f "dtw.kd.exe" >/dev/null || break
done
printf 'kd-hang: the capture wrote %s (%s bytes)\n' "$KDOUT" "$(wc -c < "$KDOUT" 2>/dev/null || echo 0)"
