#!/usr/bin/env bash
# Stage the five attribution-row arm images, running the emulation gate on every candidate before
# its image is written (plan/0012/REMEDIATION.md decision 1).
#
# Why this exists. The first five arm images were staged by a bespoke copy loop that never ran the
# emulation gate, while channel-image.sh already gates every candidate before it becomes a channel.
# A graft defect in the added section header reached the card through that bypass; this script makes
# the gated path the only path this tree stages arms through. It is the same discipline channel-image
# applies to its variants: refuse while a guest is live, gate the candidate, copy the base channel,
# write one file, read the deployed hash back from inside the image, and record it.
#
# Usage: stage-arm-channels.sh
#        Environment overrides: BASE_CHANNEL, CHANNEL_DIR, OUT_TSV, BASE_BINARY, MOUNT_POINT
set -euo pipefail
RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BASE_CHANNEL=${BASE_CHANNEL:-$RIG/gpudrv.img}
BASE_BINARY=${BASE_BINARY:-$RIG/work/rea/stageE-ati2mtag.sys}
CHANNEL_DIR=${CHANNEL_DIR:-$RIG/work/channels}
OUT_TSV=${OUT_TSV:-$RIG/work/evidence/attribution-20261215/channels.tsv}
M=${MOUNT_POINT:-/mnt/gpudrv}
PY=${PY:-$RIG/venv/bin/python}

if "$RIG/guest-running.sh" check >/dev/null; then
  printf 'a QEMU is running and may hold this image open; refusing to stage arms\n' >&2
  exit 2
fi
[ -f "$BASE_CHANNEL" ] || { printf 'no base channel image: %s\n' "$BASE_CHANNEL" >&2; exit 2; }
[ -f "$BASE_BINARY" ] || { printf 'no base binary: %s\n' "$BASE_BINARY" >&2; exit 2; }

declare -A CAND=(
  [bare]="$BASE_BINARY"
  [r1]="$RIG/work/candidates/ladder-r1.sys"
  [r2]="$RIG/work/candidates/ladder-r2.sys"
  [r3]="$RIG/work/candidates/ladder-r3.sys"
  [superset]="$RIG/work/candidates/superset.sys"
)

mkdir -p "$CHANNEL_DIR" "$(dirname "$OUT_TSV")"
TMP=$(mktemp)
ATTACHED=""
cleanup() {
  if [ -n "$ATTACHED" ]; then
    sudo -n umount "$M" 2>/dev/null || true
    ATTACHED=""
  fi
  rm -f "$TMP"
}
trap cleanup EXIT

printf 'arm\tcandidate_sha256\timage\timage_sha256\n' > "$TMP"
for arm in bare r1 r2 r3 superset; do
  CAND=${CAND[$arm]}
  [ -f "$CAND" ] || { printf 'missing candidate for %s: %s\n' "$arm" "$CAND" >&2; exit 1; }

  # The gate runs before the image is copied: a candidate whose touched functions do not emulate
  # never becomes an arm and never spends a card session.
  printf '\n=== emulation gate: %s (%s) ===\n' "$arm" "$CAND"
  "$PY" "$RIG/emulation-gate.py" "$CAND" || {
    printf 'the %s candidate failed the emulation gate; nothing was staged\n' "$arm" >&2
    exit 1; }

  IMG="$CHANNEL_DIR/arm-$arm.img"
  REL="work/channels/arm-$arm.img"
  cp "$BASE_CHANNEL" "$IMG"
  OFF=$("$PY" "$RIG/partition-offset.py" "$IMG")
  sudo -n mkdir -p "$M"
  sudo -n mount -o loop,offset="$OFF" "$IMG" "$M"
  ATTACHED=1
  sudo -n cp "$CAND" "$M/drv/ati2mtag.sys"
  sync
  READ=$(sudo -n sha256sum "$M/drv/ati2mtag.sys" | cut -d' ' -f1)
  sudo -n umount "$M"
  ATTACHED=""
  ISHA=$(sha256sum "$IMG" | cut -d' ' -f1)
  printf '%s\t%s\t%s\t%s\n' "$arm" "$READ" "$REL" "$ISHA" >> "$TMP"
  printf '%s driver=%s image=%s\n' "$arm" "$READ" "$ISHA"
done
mv "$TMP" "$OUT_TSV"
printf '\nrecorded %s\n' "$OUT_TSV"
