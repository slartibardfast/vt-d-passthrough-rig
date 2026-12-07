#!/usr/bin/env bash
# Build the desktop witness for XP x64 and refuse it if the toolchain smuggled in a CRT.
#
# Why this file is not just a compile line. An earlier screenshot tool of this campaign was built
# with the default mingw-w64 link, which pulls the UCRT thunks (`api-ms-win-crt-*`), and XP x64's
# loader refused it before `main` ran. The failure was invisible from the guest: no file appeared,
# which is also what an empty desktop looks like. So the build states the era explicitly, `-nostdlib`
# with an entry of its own, and then reads the finished import table and refuses anything naming a
# CRT. A build that passes prints the versions it stamped, so a reader can check them against the
# loader's requirement rather than against this comment.
#
# Usage: ./build-desktop-witness.sh [--out PATH]
set -uo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SRC="$RIG/install-channel/desktop-witness.c"
OUT="$RIG/install-channel/desktop-witness.exe"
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

# `--check` runs the refusal against a binary that already exists. The test uses it against a
# default-link build, which is the exact shape XP refused, so the guard is proved to bite rather
# than merely present.
if [ -n "$CHECK_ONLY" ]; then
  command -v "$OBJDUMP" >/dev/null || { printf 'no %s to read the imports with\n' "$OBJDUMP" >&2; exit 127; }
  test -f "$CHECK_ONLY" || { printf 'no binary at %s\n' "$CHECK_ONLY" >&2; exit 2; }
  IMPORTS=$("$OBJDUMP" -p "$CHECK_ONLY" | awk '/DLL Name/ {print $3}')
  BAD=$(printf '%s\n' "$IMPORTS" | grep -iE "api-ms-win-crt|ucrtbase|^msvcrt" || true)
  if [ -n "$BAD" ]; then
    printf 'REFUSED: %s names a CRT, and XP x64 will not load it: %s\n' "$CHECK_ONLY" "$BAD" >&2
    exit 1
  fi
  printf 'ok: %s names no CRT\n' "$CHECK_ONLY"
  exit 0
fi

command -v "$CC" >/dev/null || { printf 'no %s: install mingw-w64 (the package is gcc-mingw-w64-x86-64)\n' "$CC" >&2; exit 127; }
test -f "$SRC" || { printf 'no source at %s\n' "$SRC" >&2; exit 2; }

"$CC" -Os -Wall -nostdlib -e EntryPoint \
      -Wl,--subsystem,console:5.02 -Wl,--major-os-version,5 -Wl,--minor-os-version,2 \
      -o "$OUT" "$SRC" -luser32 -lgdi32 -lkernel32 || { printf 'the witness did not compile\n' >&2; exit 1; }

if ! command -v "$OBJDUMP" >/dev/null; then
  printf 'built %s, but %s is absent, so the import table was NOT checked\n' "$OUT" "$OBJDUMP" >&2
  exit 3
fi

IMPORTS=$("$OBJDUMP" -p "$OUT" | awk '/DLL Name/ {print $3}')
printf 'imports: %s\n' "$(echo "$IMPORTS" | tr '\n' ' ')"
BAD=$(printf '%s\n' "$IMPORTS" | grep -iE "api-ms-win-crt|ucrtbase|^msvcrt" || true)
if [ -n "$BAD" ]; then
  printf 'REFUSED: the link pulled in a CRT, and XP x64 will not load it: %s\n' "$BAD" >&2
  printf '  remedy: build with -nostdlib and an explicit entry, as this script does; the witness\n' >&2
  printf '  may call kernel32, user32 and gdi32 only\n' >&2
  exit 1
fi
printf 'subsystem and OS versions: %s\n' \
  "$("$OBJDUMP" -p "$OUT" | awk '/MajorSubsystemVersion|MinorSubsystemVersion|MajorOSystemVersion|MinorOSystemVersion/ {printf "%s=%s ", $1, $2}')"
printf 'ok: %s names no CRT and asks for subsystem 5.02\n' "$OUT"
