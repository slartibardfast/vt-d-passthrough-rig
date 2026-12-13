#!/usr/bin/env bash
set -euo pipefail

RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
export WINEPREFIX=${WINEPREFIX:-$RIG/wineprefix}
export WINEDEBUG=-all
export LD_PRELOAD=$RIG/ttyshim.so
KDIN=${KDIN:-/tmp/opencode/kdin}
KDOUT=${KDOUT:-/tmp/opencode/kdout.log}

# The symbol path (plan/0012's launch path): the public Microsoft server through a local
# cache inside the prefix. The cache is created before wine runs; if the server no longer
# serves this build's PDBs, the record says so and the kd command set falls back to raw
# reads and the PnP-path breakpoint.
KD_SYMBOL_PATH=${KD_SYMBOL_PATH:-srv*C:\\dtw\\symcache*https://msdl.microsoft.com/download/symbols}
mkdir -p "$WINEPREFIX/drive_c/dtw/symcache"

for drive in "$WINEPREFIX"/dosdevices/*:; do
  [ -L "$drive" ] || continue
  if [ "$(readlink -- "$drive")" = / ]; then
    printf 'refusing host-root Wine drive mapping: %s\n' "$drive" >&2
    exit 1
  fi
done

cd "$WINEPREFIX/drive_c"
# The FIFO is opened read-write: a bare reader open blocks forever without a writer, and a
# first writer open blocks the same way without the reader (measured 2026-12-13, the first
# kd-none boot's kd.exe never started). O_RDWR opens at once, and the held descriptor keeps
# the FIFO writable for the operator's whole session, so commands land whenever they are
# written and kd.exe reads them across the wire.
# A KD_B=1 boot breaks in with the debugger's own -b during its initial communication: the
# kd-none boots' kd.exe waited for the target's packet first and never left its reconnect
# loop, so the debugger initiating is the next probe on the wire's same shape.
KD_FLAGS=()
case "${KD_B:-}" in
  1) KD_FLAGS+=("-b") ;;
esac
KD_ARGS="$KD_FLAGS"
case "${KD_C:-}" in
  "") ;;
  *) KD_FLAGS+=(-c "$KD_C") ;;
esac
exec 3<> "$KDIN"
wine 'C:\dtw\kd.exe' -y "$KD_SYMBOL_PATH" -k 'com:port=\\.\COM1,baud=115200' "${KD_FLAGS[@]}" <&3 > "$KDOUT" 2>&1
