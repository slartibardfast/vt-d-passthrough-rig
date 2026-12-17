#!/usr/bin/env bash
# Build the GDI 2D benchmark for XP x64 and refuse any binary that names a CRT.
#
# The rule is the desktop witness's, for the same reason: a default mingw-w64 link pulls the
# UCRT thunks and XP x64's loader refuses them before main, which from inside the guest is
# indistinguishable from a benchmark that never ran. So the build is -nostdlib with an explicit
# entry, and the import table is read back and refused if it names a CRT.
#
# Usage: benchmarks/build-gdi2d-bench.sh [--out PATH] [--check PATH]
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
SRC="$RIG/benchmarks/gdi2d-bench.c"
OUT="$RIG/benchmarks/gdi2d-bench.exe"
CC="${CC:-x86_64-w64-mingw32-gcc}"
OBJDUMP="${OBJDUMP:-x86_64-w64-mingw32-objdump}"

CHECK_ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT=${2:-}; shift 2;;
    --check) CHECK_ONLY=${2:-}; shift 2;;
    *) printf 'unknown argument: %s\nusage: %s [--out PATH] [--check PATH]\n' "$1" "$0" >&2; exit 2;;
  esac
done

check_imports() {
  local exe=$1
  command -v "$OBJDUMP" >/dev/null || {
    printf 'no %s to read the imports with\n' "$OBJDUMP" >&2; exit 127; }
  test -f "$exe" || { printf 'no binary at %s\n' "$exe" >&2; exit 2; }
  local bad
  BAD=$("$OBJDUMP" -p "$exe" | awk '/DLL Name/ {print $3}' \
        | grep -iE "api-ms-win-crt|ucrtbase|^msvcrt" || true)
  if [ -n "$BAD" ]; then
    printf 'REFUSED: %s names a CRT, and XP x64 will not load it: %s\n' "$exe" "$BAD" >&2
    exit 1
  fi
  printf 'ok: %s names no CRT\n' "$exe"
}

if [ -n "$CHECK_ONLY" ]; then
  check_imports "$CHECK_ONLY"
  exit 0
fi

command -v "$CC" >/dev/null || {
  printf 'no %s: install mingw-w64 (the package is gcc-mingw-w64-x86-64)\n' "$CC" >&2; exit 127; }
test -f "$SRC" || { printf 'no source at %s\n' "$SRC" >&2; exit 2; }

"$CC" -Os -Wall -nostdlib -e EntryPoint \
      -Wl,--subsystem,console:5.02 -Wl,--major-os-version,5 -Wl,--minor-os-version,2 \
      -o "$OUT" "$SRC" -luser32 -lgdi32 -lkernel32 || {
  printf 'the benchmark did not compile\n' >&2; exit 1; }

IMPORTS=$("$OBJDUMP" -p "$OUT" | awk '/DLL Name/ {print $3}')
printf 'imports: %s\n' "$(echo "$IMPORTS" | tr '\n' ' ')"
BAD=$(printf '%s\n' "$IMPORTS" | grep -iE "api-ms-win-crt|ucrtbase|^msvcrt" || true)
if [ -n "$BAD" ]; then
  printf 'REFUSED: the link pulled in a CRT, and XP x64 will not load it: %s\n' "$BAD" >&2
  exit 1
fi
printf 'ok: %s names no CRT and asks for subsystem 5.02\n' "$OUT"
