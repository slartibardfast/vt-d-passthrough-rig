#!/usr/bin/env bash
# signal-state.sh - the feed signal verdict: no-signal, signal-black,
# signal-content. Reads the GLKVM feed through cdp.py and classifies the
# canvas region (the UI chrome cropped away).
set -u
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
OUT=$RIG/work/signal-state.txt
mkdir -p "$RIG/work"
rm -f /tmp/opencode/signal-state.png
shot=$(timeout 90 python3 "$RIG/cdp.py" shot /tmp/opencode/signal-state.png 2>&1)
if [ ! -f /tmp/opencode/signal-state.png ]; then
  echo "no-signal (no feed capture: $shot)" > "$OUT"
  cat "$OUT"
  exit 0
fi
# The classifier lives in signal_state.py so that `console-split.py` and this script cannot drift into
# two definitions of what a picture is. The contract is the one this file has always kept: stdout is the
# verdict word alone, and $OUT holds the verdict with the measurements behind it.
python3 "$RIG/signal_state.py" --file /tmp/opencode/signal-state.png --out "$OUT" | head -1 | cut -d" " -f1
