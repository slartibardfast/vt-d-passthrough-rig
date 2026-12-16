#!/usr/bin/env bash
# The C-E confirmation row (plan/0012): eighty judged XP boots in the seeded order, forty per
# ending arm. Each row: a state guest of the row's kind and ending, then the judged XP boot;
# the launcher takes the witnesses on every boot. A state guest that ends other than its arm
# intended is recorded as it ended and replaced by a fresh state guest of the same kind before
# the judged boot. The runner skips judged rows and stops at the window's edge.
#
# Usage: ce-run.sh <order.tsv> [--dry-run]
set -uo pipefail
cd "$(dirname "$0")"
RIG=$(pwd)
ORDER=${1:?usage: ce-run.sh <order.tsv> [--dry-run]}
DRY=${2:-}
S=${CE_EVIDENCE:-$RIG/work/evidence/ce-row-20261213}
P=$S/progress.log
mkdir -p "$S"
Q=/home/dconnolly/agentic-winxp-x64-r290x/software/qemu-hawaii-passthrough/main/build/bin/qemu-system-x86_64
T='vfio_pci_reset*,vfio_quirk_ati_bonaire*'
export GLKVM_PASS=$(cat ~/.config/agentic-winxp-x64/glkvm.pass)
say() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >> "$P"; }

window_open() {  # the same bounds the launcher holds (06:15 to 12:00 UTC closed)
  local now=${WINDOW_NOW:-$(date -u +%H%M)}
  [ "$now" -ge 1200 ] || [ "$now" -lt 615 ]
}

xp_ended_as_intended() {  # <run> <ending>: at its session, measured shutdown, the arm's witness
  python3 - "$1" "$2" <<'PY'
import json, os, sys
run, ending = sys.argv[1], sys.argv[2]
try:
    j = json.load(open(os.path.join(run, "run.json")))
except Exception:
    raise SystemExit(1)
ok = j.get("session_ready") is True and j.get("outcome") == "measured-shutdown"
mark = "powerdown.out" if ending == "clean" else "quit.out"
ok = ok and os.path.exists(os.path.join(run, mark))
raise SystemExit(0 if ok else 1)
PY
}

amdgpu_ended_as_intended() {  # <run> <ending>: clean powers off, killed holds with amdgpu working
  local run=$1 ending=$2
  if [ "$ending" = clean ]; then
    grep -aq 'linux-reference: poweroff requested' "$run/serial.log" 2>/dev/null \
      && ! grep -aq 'linux-reference: holding' "$run/serial.log" 2>/dev/null
  else
    grep -aq 'linux-reference: holding' "$run/serial.log" 2>/dev/null \
      && ! grep -aq 'linux-reference: poweroff requested' "$run/serial.log" 2>/dev/null
  fi
}

state_guest() {  # state_guest <tag> <kind> <ending> <ev>: prints the state run dir, empty on refusal
  local tag=$1 kind=$2 ending=$3 ev=$4 dir out=$ev/state.txt
  case $kind-$ending in
    amdgpu-clean)
      ./capture-reference-boot.sh --evidence "$ev/state-evidence.txt" \
        --expect any --hold 150 -- --qemu "$Q" --trace "$T" --ovmf --karg linuxref.poweroff=1 \
        --pre-start-reset > "$out" 2>&1 ;;
    amdgpu-killed)
      ./capture-reference-boot.sh --evidence "$ev/state-evidence.txt" \
        --expect working --hold 150 -- --qemu "$Q" --trace "$T" --ovmf --pre-start-reset \
        > "$out" 2>&1 ;;
    xp-clean)
      ./run-experiment.sh --golden work/goldens/os.qcow2 --channel work/channels/combined.img \
        --name "$tag-state" --hold 300 > "$out" 2>&1 ;;
    xp-killed)
      ./run-experiment.sh --golden work/goldens/os.qcow2 --channel work/channels/combined.img \
        --name "$tag-state" --hold 300 --end quit > "$out" 2>&1 ;;
  esac
  [ "$kind" = xp ] && dir=$(ls -d work/runs/"$tag-state"-* 2>/dev/null | tail -1)
  # capture-reference-boot announces the run as `run: <name>` (the launcher's own
  # `run directory:` line never reaches this script's stdout), so the amdgpu branch
  # derives the run directory from that line (measured 2026-12-13, ce-03).
  [ "$kind" = amdgpu ] && dir="work/runs/$(grep -oE 'run: \S+' "$out" | tail -1 | cut -d' ' -f2)"
  printf '%s' "$dir"
}

for row in $(cat "$ORDER"); do
  ev=$S/$row; mkdir -p "$ev"
  if [ -s "$ev/verdict.txt" ]; then
    say "$row skip (already judged)"
    continue
  fi
  if ! window_open; then
    say "$row stop: the window is closed; the row stays for the next window"
    break
  fi
  kind=${row##*-*-}; kind=${kind%%-*}; kind=$(printf '%s' "$row" | cut -d- -f3)
  ending=$(printf '%s' "$row" | cut -d- -f4)
  [ -n "$DRY" ] && { printf '%s: state guest %s %s, then the judged boot\n' "$row" "$kind" "$ending"; continue; }

  # The state guest, replaced until it ends as its arm intended (at most three tries: a run
  # that cannot end right three times in a row is the machine speaking, not chance).
  dir=""
  for try in 1 2 3; do
    say "$row state guest try $try ($kind $ending) start"
    dir=$(state_guest "$row" "$kind" "$ending" "$ev")
    # The braces group each arm's check to its own kind test: A && B || C && D parses as
    # ((A && B) || C) && D, which would run the amdgpu check last on every xp row and read
    # its verdict from a serial.log the xp run never has (measured 2026-12-13, ce-01).
    if [ -n "$dir" ] && { { [ "$kind" = xp ] && xp_ended_as_intended "$dir" "$ending"; } \
        || { [ "$kind" = amdgpu ] && amdgpu_ended_as_intended "$dir" "$ending"; }; }; then
      say "$row state guest ended as intended ($dir)"
      break
    fi
    say "$row state guest ended otherwise; recorded and replaced"
    printf 'ended otherwise, try %s, dir %s\n' "$try" "$dir" >> "$ev/replaced.log"
    dir=""
  done
  [ -n "$dir" ] || { say "$row stop: the state guest would not end as its arm intended"; break; }

  # The judged boot, with the witnesses the registration names. smc-sram reads the card's
  # resource5, which is root-only, so it rides sudo -n (measured 2026-12-13, ce-04: the
  # unprivileged call refused with PermissionError and the row carried the refusal).
  sudo -n /usr/bin/python3 hawaii_cfg_reset.py smc-sram --smc-bytes 64 > "$ev/smc-sram-before.json" 2>&1 \
    || say "$row note: smc-sram refused; the row carries the refusal"
  say "$row judged boot start"
  ./run-experiment.sh --golden work/goldens/os.qcow2 --channel work/channels/combined.img \
    --name "$row-xp" --hold 600 > "$ev/judged.txt" 2>&1
  run=$(ls -d work/runs/"$row-xp"-* | tail -1)
  /usr/bin/python3 load-verify.py --run "$run" 2>/dev/null | tail -1 > "$ev/verdict.txt"
  cp "$run"/intx-*.json "$ev/" 2>/dev/null || true
  /usr/bin/python3 work/evidence/x1-20261212/smc-pc-after.py > "$ev/smc-after.txt" 2>&1 \
    || say "$row note: smc-pc-after refused; the row carries the refusal"
  # Seal the judged run at guest end, so later judges read frozen bytes not live files
  # (plan/0013#evidence-sealed-at-guest-end).
  /usr/bin/python3 "$RIG/seal_evidence.py" "$run" >/dev/null 2>&1 \
    || say "$row note: sealing the run failed; the judge will refuse the unsealed run"
  say "$row judged $(cat "$ev/verdict.txt") run=$(basename "$run")"
  sudo -n chown -R dconnolly:dconnolly "$S" 2>/dev/null
done
say "ce-run pass ends"
