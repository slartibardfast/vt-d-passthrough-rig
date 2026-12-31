#!/usr/bin/env bash
# One experiment: a fresh overlay on a read-only golden, a private copy of the channel, one
# boot through the launcher, and the evidence read back off the overlay after the guest ends
# the run.
#
# Why this shape. call/0010 puts the layering at the disk because QEMU refuses machine
# snapshots while a VFIO device is assigned, and call/0011 puts the variant on the channel
# because the OS image is identical across variants. The two together mean a run is: golden
# read-only, overlay disposable, channel copied, one boot, no install, no OS copy. The guest
# ends the run with its own shutdown, so the host waits on QEMU exiting instead of polling a
# FAT volume that can lag a minute behind the guest.
#
# What it refuses, and why each refusal exists:
#   - a running QEMU, because two guests on this card and disk pair produce evidence L cannot
#     attribute to either;
#   - a golden handed to it as the thing to boot, because the golden is shared read-only state
#     and writing to it destroys every later run's parent;
#   - a channel that is the golden, because a variant that shares its mutable artifact with
#     read-only state is not a variant;
#   - a raw disk as the golden, because a qcow2 overlay cannot back onto a raw file, and a
#     runner that "helpfully" converted one would be silently making a second golden;
#   - a boot the host configuration of the reset protocol does not cover, because a secondary bus
#     reset after a guest has used this card leaves it not ready and only a cold boot brings it back
#     (the protocol's host configuration, re-checked on every boot because a reboot drops sysfs
#     settings);
#   - a boot the pre-start step refuses, or one whose step line it cannot find, because a card of
#     unknown state turns the run into a measurement of whatever the launch before it left
#     (call/0031, call/0037). Every boot this loop takes is a stepped boot; there is no flag to
#     skip the step, and `--dry-run` only prints that the step would run;
#   - a boot the host cannot take off huge pages, because THP-backed guest RAM gets PTEs this
#     VT-d revision rejects, and the reason-0x0c faults that follow read as a wedge (call/0022).
#
# It never names a QEMU command line of its own. The plan it prints comes from run-driver.sh
# with PRINT_ONLY=1, so a dry run cannot drift from a real boot, and the boot itself goes
# through start-boot-detached.sh, which is the only launcher that survives the caller's
# process group.
#
# Usage: run-experiment.sh --golden <qcow2> --channel <img> --name NAME
#                          [--runs DIR] [--timeout SECONDS] [--hold SECONDS] [--no-bootlog]
#                          [--display-dll FILE] [--dest DIR] [--force]
#                          [--prepare-only] [--dry-run]
#        run-experiment.sh --list-evidence <mounted-system-volume>
#
# Exit: 0 the run is recorded, 2 a guard or a bad argument refused it, 4 the card refused the boot.
#
# --hold is how a run ends. Nothing inside the guest closes it: the driver-install batch on
# the channel REBOOTS, so a runner that waited for a self-shutdown would wait until its
# timeout and record a crash that never happened. The host therefore holds the session open
# long enough to reach a desktop and capture a frame, asks the machine to close through the
# monitor (system_powerdown, an ACPI request, not a reset), and then waits for QEMU to exit
# on its own so the writeback cache and the hive logs land clean. --no-bootlog skips the
# loader flag; it exists for a synthetic image with no system volume, not for a real run.
# --end quit ends the guest with the monitor `quit` instead: no ACPI request, the C-E
# killed arm's ending (plan/0012), so the guest is killed at its session after the hold.
#
# --display-dll installs one user-mode DLL into the overlay's system32. The registry has named
# `ati2dvag` as the display driver for every boot of this campaign, and the file has never been on the
# OS volume, so win32k opens the path, fails, and takes `vga.dll` instead. A run that is meant to
# settle the display question has to put the file there first, and it has to say so in its own record.
# The copy goes into the overlay and never into the golden, so the write stays disposable and every
# earlier run's cited `golden_sha256` keeps resolving.
set -uo pipefail

RIG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
GOLDEN="" CHANNEL="" NAME="" RUNS="$RIG/work/runs" TIMEOUT=600 PREPARE="" DRY="" TREE=""
HOLD=240 ENDING=powerdown NO_BOOTLOG="" DEST="" FORCE="" DISPLAY_DLL="" CLASS_BINDING="" CLASS_KEY="" DISPLAY_MODE="" DISPLAY_PACKAGE="" DISPLAY_INF="" DROP_PHANTOMS="" DISPLAY_OMIT="" KERNEL_DUMP="" GUEST_FILES="" OVERLAY_EDIT="" NO_DEBUG="" HOOK="" DUMP_MODE="" SMC_TRACE="" KD_CLIENT=""

while [ $# -gt 0 ]; do
  case "$1" in
    --golden) GOLDEN=${2:-}; shift 2;;
    --channel) CHANNEL=${2:-}; shift 2;;
    --name) NAME=${2:-}; shift 2;;
    --runs) RUNS=${2:-}; shift 2;;
    --timeout) TIMEOUT=${2:-}; shift 2;;
    --hold) HOLD=${2:-}; shift 2;;
    --end) ENDING=${2:-}; shift 2;;
    --dest) DEST=${2:-}; shift 2;;
    --force) FORCE=1; shift;;
    --display-dll) DISPLAY_DLL=${2:-}; shift 2;;
    --class-binding) CLASS_BINDING=${2:-}; shift 2;;
    --class-key) CLASS_KEY=${2:-}; shift 2;;
    --display-mode) DISPLAY_MODE=${2:-}; shift 2;;
    --display-package) DISPLAY_PACKAGE=${2:-}; shift 2;;
    --display-inf) DISPLAY_INF=${2:-}; shift 2;;
    --drop-phantom-monitors) DROP_PHANTOMS=1; shift;;
    --display-omit) DISPLAY_OMIT=${2:-}; shift 2;;
    --kernel-dump) KERNEL_DUMP=1; shift;;
    --guest-files) GUEST_FILES=${2:-}; shift 2;;
    --no-debug-switch) NO_DEBUG=1; shift;;
    --startup-hook) HOOK=${2:-}; shift 2;;
    --dump-mode) DUMP_MODE=${2:-}; shift 2;;
    --no-bootlog) NO_BOOTLOG=1; shift;;
    --smc-trace) SMC_TRACE=1; shift;;
    --kd-none) KD_CLIENT=none; shift;;
    --prepare-only) PREPARE=1; shift;;
    --overlay-edit) OVERLAY_EDIT=${2:-}; shift 2;;
    --dry-run) DRY=1; shift;;
    --list-evidence) TREE=${2:-}; shift 2;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2;;
  esac
done

# Guest S3 is refused until a protocol call permits it (plan/0013#the-s3-safety-analysis):
# run-driver.sh carries the ACPI controller's disable_s3 global, and the experiment refuses an
# environment that would re-enable it before creating anything.
if [ -n "${ALLOW_GUEST_S3:-}" ] && [ "${ALLOW_GUEST_S3}" != 0 ]; then
  printf 'refusing guest S3: ALLOW_GUEST_S3=%s is set; no protocol call permits guest S3 (plan/0013#the-s3-safety-analysis)\n' "$ALLOW_GUEST_S3" >&2
  exit 2
fi

# The files a run owes, in one place. The volatile video device map is here because
# HARDWARE is built at boot and exists on no disk: an offline read of an overlay cannot
# supply it, so the guest writes it during the run and the host only ever collects it.
EVIDENCE=( "WINDOWS/capture.txt" "WINDOWS/devicemap.txt" "WINDOWS/control-video.txt" "WINDOWS/devnode.txt"
           "WINDOWS/videoctl.txt" "WINDOWS/enum-pci.txt" "WINDOWS/svc-ati2mtag.txt"
           "WINDOWS/setupapi.log" "WINDOWS/runid.txt" "letters-hook.txt" "WINDOWS/ntbtlog.txt"
           "WINDOWS/ati-files.txt" "WINDOWS/enum-display.txt" "WINDOWS/profile-video.txt"
           "WINDOWS/SysEvent.Evt" "WINDOWS/system32/config/system"
           "WINDOWS/desktop.bmp" "WINDOWS/display-devices.txt" )

if [ -n "$TREE" ]; then
  for rel in "${EVIDENCE[@]}"; do
    if [ -f "$TREE/$rel" ]; then
      printf '%s\tpresent\n' "$rel"
    else
      printf '%s\tabsent (the guest writes it during the run)\n' "$rel"
    fi
  done
  exit 0
fi

# A missing tool is named here, before anything else runs. The first time this script met a
# runner without qemu-utils it went on to `qemu-img info`, took an empty string as JSON, and
# failed as a traceback about a golden that was never built.
for need in qemu-img python3 realpath date; do
  command -v "$need" >/dev/null || {
    printf '%s is required; on Ubuntu and Debian %s comes from the package %s\n' "$need" \
      "$([ "$need" = qemu-img ] && echo qemu-utils || echo coreutils)" >&2
    exit 2; }
done

[ -n "$GOLDEN" ] && [ -n "$CHANNEL" ] && [ -n "$NAME" ] || {
  printf 'usage: run-experiment.sh --golden <qcow2> --channel <img> --name NAME [--timeout S] [--end powerdown|quit] [--prepare-only] [--dry-run]\n' >&2
  exit 2; }

case "$ENDING" in
  powerdown|quit) ;;
  *) printf 'unknown ending: %s (powerdown or quit)\n' "$ENDING" >&2; exit 2;;
esac

# The hardware window is the machine-sharing contract, and a boot outside it is outside the
# bounds. The row runners carry the same guard; this one is the launcher's, because a boot taken
# from anywhere else has the same effect on a shared machine (2026-12-12, 10:57Z).
# The clock is read from the machine; WINDOW_NOW exists so a test can exercise both sides of the
# condition without waiting for the hour. Production never sets it.
NOW=${WINDOW_NOW:-$(date -u +%H%M)}
# The machine's owner may open it early: WINDOW_OPENED_BY names whose word and when, and run.json keeps it.
if [ "$NOW" -lt 1200 ] && [ "$NOW" -ge 615 ]; then
  if [ -z "${WINDOW_OPENED_BY:-}" ]; then
    printf 'the hardware window is closed (06:15 to 12:00 UTC); no guest is started\n' >&2
    exit 2
  fi
  printf 'the closed hardware window was opened by %s\n' "$WINDOW_OPENED_BY" >&2
fi
# The guest check comes from guest-running.sh, which holds the rule and the reason for it:
# a command-line match was measured catching shells that only mention the binary.
if "$RIG/guest-running.sh" check >/dev/null; then
  printf 'a QEMU is already running; one guest at a time on this GPU and disk pair\n' >&2
  exit 2
fi
test -f "$GOLDEN" || { printf 'no golden: %s\n' "$GOLDEN" >&2; exit 2; }
test -f "$CHANNEL" || { printf 'no channel image: %s\n' "$CHANNEL" >&2; exit 2; }
# Both paths become absolute here, and that is not cosmetic. `qemu-img create -b` resolves a
# relative backing path against the directory of the image being created, not the working
# directory, so a golden given as work/goldens/os.qcow2 was looked for inside the run directory
# and the first real control run died with "Could not open backing image" on a file that was
# plainly there. The comparison below needs absolute paths for the same reason.
GOLDEN=$(realpath "$GOLDEN")
CHANNEL=$(realpath "$CHANNEL")

GOLDEN_INFO=$(qemu-img info --output=json "$GOLDEN")
GOLDEN_FMT=$(printf '%s' "$GOLDEN_INFO" | python3 -c 'import json,sys; print(json.load(sys.stdin)["format"])')
if [ "$GOLDEN_FMT" != "qcow2" ]; then
  printf 'the golden must be qcow2 so an overlay can back onto it; %s is %s\n' "$GOLDEN" "$GOLDEN_FMT" >&2
  exit 2
fi
if [ "$(realpath "$CHANNEL")" = "$(realpath "$GOLDEN")" ]; then
  printf 'the channel image must not be the golden: the golden is read-only shared state\n' >&2
  exit 2
fi

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
NONCE="$NAME-$STAMP"
# A variant task's verify command names a stable directory (`work/runs/descriptor`), because a table
# that has to be re-derivable cannot cite a path whose name carries a clock. --dest places the run
# there. The nonce is not changed by it: the run still signs its captures with name-and-stamp, so
# two boots into one directory can never be confused for one another, and a second boot is refused
# until the record it would overwrite is deliberately replaced.
if [ -n "$DISPLAY_DLL" ]; then
  case "$DISPLAY_DLL" in /*) ;; *) DISPLAY_DLL="$RIG/$DISPLAY_DLL";; esac
  test -f "$DISPLAY_DLL" || { printf 'no display DLL to install at %s\n' "$DISPLAY_DLL" >&2; exit 2; }
fi

if [ -n "$CLASS_BINDING" ]; then
  case "$CLASS_BINDING" in /*) ;; *) CLASS_BINDING="$RIG/$CLASS_BINDING";; esac
  test -f "$CLASS_BINDING" || { printf 'no INF to bind the class node from at %s\n' "$CLASS_BINDING" >&2
                               exit 2; }
fi

if [ -n "$DEST" ]; then
  RUN="$DEST"
  case "$RUN" in
    /*) ;;
    *) RUN="$RIG/$RUN";;
  esac
  if [ -e "$RUN/run.json" ] && [ -z "$FORCE" ]; then
    printf '%s already holds a run; a second boot there would overwrite the record\n' "$RUN" >&2
    printf 'its nonce is %s. Pass --force to replace it, or let the runner name the directory\n' \
      "$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('nonce','?'))" \
        "$RUN/run.json" 2>/dev/null || printf 'unreadable')" >&2
    exit 2
  fi
else
  RUN="$RUNS/$NONCE"
fi
OVERLAY="$RUN/overlay.qcow2"
RUN_CHANNEL="$RUN/gpudrv.img"
RUN_JSON="$RUN/run.json"
# Every per-run artifact lives in the run directory. Three of them were fixed paths before, which
# meant a second run overwrote the first: the firmware log (`/tmp/opencode/seabios.log`), the KD
# socket the collector listens on, and the collector's own module log. A fixed KD socket is worse
# than a lost log, because kdc.py loops forever on it: a collector left over from an earlier boot
# races the fresh one to accept the guest, and the run cannot tell which stream it is reading.
# The socket stays short and lives beside the run rather than inside it: an AF_UNIX path is capped
# at 108 bytes, and the run directory name is already 106 of them. A run of this loop died at once
# with "UNIX socket path ... is too long" when the socket was placed where the rule said it should
# go, which is the shape of a good rule applied past a limit nobody had written down.
KD_SOCK="/tmp/opencode/kd-$NONCE.sock"
SEABIOS_LOG="$RUN/seabios.log"
# kdc.py appends to its catch log only when it catches something, so a quiet boot would leave no
# file at all and a grader would have to guess whether nothing was caught or nothing was collected.
# An empty file is the answer to that question, written down. It is created inside prepare, because
# the run directory does not exist before prepare makes it.
COLLECTOR_CATCHES="$RUN/captor-catches.log"

if [ "${#KD_SOCK}" -gt 100 ]; then
  printf 'the KD socket path is %s bytes and the kernel caps AF_UNIX at 108: %s\n' \
    "${#KD_SOCK}" "$KD_SOCK" >&2
  printf 'shorten --runs or the run name; QEMU will refuse to start otherwise\n' >&2
  exit 2
fi

prepare() {
  mkdir -p "$RUN"
  touch "$COLLECTOR_CATCHES" || return 2
  qemu-img create -f qcow2 -b "$GOLDEN" -F qcow2 "$OVERLAY" >/dev/null || return 2
  cp "$CHANNEL" "$RUN_CHANNEL" || return 2
  # The manifest travels with the image. A run that cites a manifest by absolute path is citing a
  # file that can be edited or removed later, and its record then cannot be re-read; a copy inside
  # the run directory is the same bytes forever, and the run is what a later session has.
  if [ -f "${CHANNEL%.img}.json" ]; then
    cp "${CHANNEL%.img}.json" "$RUN/channel-manifest.json" || return 2
  fi
  python3 - "$RUN_JSON" "$GOLDEN" "$OVERLAY" "$RUN_CHANNEL" "$NONCE" "$NAME" "$TIMEOUT" \
    "$CHANNEL" <<'PY'
import datetime, hashlib, json, os, sys
out, golden, overlay, channel, nonce, name, timeout, channel_source = sys.argv[1:9]
data = {
    "name": name,
    "nonce": nonce,
    "created": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "golden": os.path.abspath(golden),
    "golden_sha256": hashlib.sha256(open(golden, "rb").read()).hexdigest(),
    "overlay": os.path.abspath(overlay),
    "channel": os.path.abspath(channel),
    "channel_source": os.path.abspath(channel_source),
    "channel_sha256": hashlib.sha256(open(channel, "rb").read()).hexdigest(),
    "timeout_seconds": int(timeout),
    "outcome": "prepared",
}
# A channel image built by channel-image.sh has a manifest beside it naming the candidate driver it
# holds. Carrying that hash into the run record is what lets `delta-verify.sh` say this boot ran the
# file that build claimed, rather than whatever file happened to be on the volume. A manifest that
# names no candidate is a defect in the build, so it stops the run rather than passing quietly.
channel_manifest = os.path.splitext(os.path.abspath(channel_source))[0] + ".json"
if os.path.isfile(channel_manifest):
    try:
        record = json.load(open(channel_manifest))
    except json.JSONDecodeError as exc:
        raise SystemExit("the channel manifest %s does not parse: %s" % (channel_manifest, exc))
    if "candidate_sha256" not in record:
        raise SystemExit("%s names no candidate_sha256, so this boot cannot be bound to a build"
                         % channel_manifest)
    for key in ("candidate_sha256", "variant", "ops_manifest", "rollback_sha256"):
        if key in record:
            data[key] = record[key]
    data["channel_manifest"] = channel_manifest
    if os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(channel)), "channel-manifest.json")):
        data["channel_manifest_copy"] = os.path.join(
            os.path.dirname(os.path.abspath(channel)), "channel-manifest.json")
        data["channel_manifest_sha256"] = hashlib.sha256(
            open(channel_manifest, "rb").read()).hexdigest()
json.dump(data, open(out, "w"), indent=2, sort_keys=True)
PY
}

amend() {
  python3 - "$RUN_JSON" "$@" <<'PY'
import json, sys
path, *pairs = sys.argv[1:]
data = json.load(open(path))
for pair in pairs:
    key, _, value = pair.partition("=")
    try:
        data[key] = json.loads(value)
    except json.JSONDecodeError:
        data[key] = value
json.dump(data, open(path, "w"), indent=2, sort_keys=True)
PY
}

# The H-int witness (plan/0012): the device's real interrupt configuration and the host's VFIO INTx
# count. It reads sysfs and /proc/interrupts; it writes nothing to the card.
intx_state() {   # intx_state <tag> <outfile> [extra args]
  local tag=$1 out=$2; shift 2
  # Root reads the whole config space: the unprivileged read stops at 64 bytes and the MSI
  # capability sits at 0xA0 on this card (plan/0012).
  sudo -n /usr/bin/python3 "$RIG/intx-state.py" "$@" --label "$tag" >"$out" 2>/dev/null || \
    printf 'intx: the %s sample could not be taken\n' "$tag"
}

# The collector is single-occupancy on its socket, so a stale one is refused for the same reason a
# second QEMU is: not because it is untidy, but because the run's evidence would come from one of
# two possible writers.
if "$RIG/kdc-running.sh" check >/dev/null; then
  printf 'a kernel-debugger collector is already running: %s\n' \
    "$("$RIG/kdc-running.sh" pids | tr '\n' ' ')" >&2
  printf 'it would race this boot for the KD socket. Run: ./kdc-running.sh stop\n' >&2
  exit 2
fi

prepare || { printf 'prepare failed; nothing was booted\n' >&2; exit 2; }
printf 'run directory: %s\n' "$RUN"
printf 'nonce: %s\n' "$NONCE"

printf 'plan: boot the overlay, never the golden\n'
printf 'plan: overlay %s backs onto %s\n' "$OVERLAY" "$GOLDEN"
printf 'plan: channel copy %s\n' "$RUN_CHANNEL"
KD_SOCK="$KD_SOCK" SEABIOS_LOG="$SEABIOS_LOG" \
PRINT_ONLY=1 WORK="$OVERLAY" CHANNEL="$RUN_CHANNEL" FORMAT=qcow2 CACHE=writeback GLINET=none \
  LOGDIR="$RUN" LOG="$RUN/driver-stage.log" "$RIG/run-driver.sh" || { printf 'the launcher refused the plan\n' >&2; exit 2; }

if [ -n "$DRY" ]; then
  printf 'plan: the overlay is given /bootlog, the Startup trigger, and the nonce, unless --no-bootlog\n'
  [ -z "$DISPLAY_PACKAGE" ] || printf 'plan: the overlay is given the package at %s, by the INF list\n' \
    "$DISPLAY_PACKAGE"
  [ -z "$GUEST_FILES" ] || printf 'plan: the overlay is given the files in %s at C:\\DBG\n' "$GUEST_FILES"
  [ -n "$HOOK" ] && printf 'plan: the startup trigger is %s\n' "$HOOK"
  [ -z "$NO_DEBUG" ] || printf 'plan: the boot entry carries no debug switches, so a bugcheck writes its dump\n'
  [ -z "$KERNEL_DUMP" ] || printf 'plan: a bugcheck writes a kernel dump the debugger can open\n'
  [ -n "$DISPLAY_OMIT" ] && printf 'plan: the package withholds %s by request\n' "$DISPLAY_OMIT"
  [ -z "$DROP_PHANTOMS" ] || printf 'plan: the overlay loses the monitors that carry no EDID\n'
  [ -z "$CLASS_KEY" ] || printf 'plan: the class binding rewrites node %s in place\n' "$CLASS_KEY"
  [ -z "$DISPLAY_MODE" ] || printf 'plan: the overlay asks the attached display for %s\n' \
    "$DISPLAY_MODE"
  [ -z "$DISPLAY_DLL" ] || printf 'plan: the overlay is given %s in system32\n' \
    "$(basename "$DISPLAY_DLL")"
  [ -z "$CLASS_BINDING" ] || printf 'plan: the class node on the overlay volume is bound from %s\n' \
    "$(basename "$CLASS_BINDING")"
  printf 'plan: the protocol blocks every bus-reset path on the card and takes the host configuration if a reboot dropped it\n'
  printf 'plan: the pre-start step puts the card in a known state, and its line is copied into run.json\n'
  printf 'plan: guest memory is kept off huge pages for the boot, and the policy is restored after\n'
  printf 'plan: the run is held %ss, then closed through the monitor, so the hives flush\n' "$HOLD"
  printf 'plan: evidence is read back from a read-only nbd attachment with its timestamps\n'
  printf 'dry run: prepared and planned, and no QEMU was started\n'
  exit 0
fi
if [ -n "$PREPARE" ]; then
  printf 'prepared only: no boot was started\n'
  exit 0
fi

if [ -z "$NO_BOOTLOG" ] || [ -n "$DISPLAY_DLL" ] || [ -n "$CLASS_BINDING" ]; then
  # Three settings, one image, one proof pass. The loader flag makes ntbtlog.txt exist; the trigger
  # is what the guest runs at logon to answer the questions no offline read can ask; and the nonce
  # is what lets the grader tell a file this run wrote from a file the golden handed over. Those
  # last two were the whole of one failed control: the golden carried a November-14 trigger, so the
  # captures L graded were inherited or missing, and nothing could say which.
  SETTINGS=(--image "$OVERLAY" --record "$RUN")
  if [ -z "$NO_BOOTLOG" ]; then
    SETTINGS+=(--bootlog --startup-hook "${HOOK:-$RIG/install-channel/startup-hook.bat}" --runid "$NONCE")
  fi
  [ -z "$DISPLAY_DLL" ] || SETTINGS+=(--display-dll "$DISPLAY_DLL")
  [ -z "$CLASS_BINDING" ] || SETTINGS+=(--class-binding "$CLASS_BINDING")
  [ -z "$CLASS_KEY" ] || SETTINGS+=(--class-key "$CLASS_KEY")
  [ -z "$DISPLAY_MODE" ] || SETTINGS+=(--display-mode "$DISPLAY_MODE")
  [ -z "$DISPLAY_PACKAGE" ] || SETTINGS+=(--display-package "$DISPLAY_PACKAGE")
  [ -z "$DISPLAY_INF" ] || SETTINGS+=(--display-inf "$DISPLAY_INF")
  [ -z "$DROP_PHANTOMS" ] || SETTINGS+=(--drop-phantom-monitors)
  [ -z "$KERNEL_DUMP" ] || SETTINGS+=(--kernel-dump)
  [ -z "$DUMP_MODE" ] || SETTINGS+=(--dump-mode "$DUMP_MODE")
  [ -z "$GUEST_FILES" ] || SETTINGS+=(--guest-files "$GUEST_FILES")
  [ -z "$NO_DEBUG" ] || SETTINGS+=(--no-debug-switch)
  if [ -n "$DISPLAY_OMIT" ]; then
    # Repeatable: the settings tool takes one name per flag.
    IFS=',' read -r -a OMITS <<< "$DISPLAY_OMIT"
    for one in "${OMITS[@]}"; do SETTINGS+=(--display-omit "$one"); done
  fi
  printf 'setting: the overlay is configured by golden-settings.py, which proves each setting from a second mount\n'
  "$RIG/golden-settings.py" "${SETTINGS[@]}" || {
      printf 'the overlay could not be configured; refusing to boot a run that records nothing\n' >&2
      exit 2; }
  if [ -z "$NO_BOOTLOG" ]; then
    amend "startup_hook_sha256=$(sha256sum "$RIG/install-channel/startup-hook.bat" | cut -d' ' -f1)"
  fi
  if [ -n "$DISPLAY_DLL" ]; then
    amend "display_dll=$(basename "$DISPLAY_DLL")" \
      "display_dll_sha256=$(sha256sum "$DISPLAY_DLL" | cut -d' ' -f1)"
  fi
  if [ -n "$CLASS_BINDING" ]; then
    amend "class_binding_inf=$(basename "$CLASS_BINDING")" \
      "class_binding_sha256=$(sha256sum "$CLASS_BINDING" | cut -d' ' -f1)"
  fi
  if [ -n "$OVERLAY_EDIT" ]; then
    # A per-run act on the overlay, beside the settings above: call/0045 takes the in-box display
    # devnode out of the contest so PnP opens the console on the vendor adapter. The edit names the
    # devnode it chose and reads the value back from a clean read-only attachment, and a refused edit
    # is a run that does not boot, because a boot that skips the act would grade the question wrong.
    printf 'overlay edit: %s\n' "$(basename "$OVERLAY_EDIT")"
    sudo /usr/bin/python3 "$OVERLAY_EDIT" --overlay "$OVERLAY" --apply || {
      printf 'the overlay edit refused; the run cannot boot an unassigned console\n' >&2
      exit 2; }
    amend "overlay_edit=$(basename "$OVERLAY_EDIT")"

  fi
fi

# host-protocol:begin
# The reset protocol's host configuration, checked on every boot because sysfs loses it at a reboot.
# A secondary bus reset after a guest has used this card leaves it not ready, and only a cold boot
# brings it back, so the protocol blocks every bus-reset path once per host boot before the first VM
# start: an empty reset_method on the GPU function keeps the function reset from firing at VFIO open,
# and the audio function held off vfio-pci keeps the device set from being wholly owned, which is what
# the bus reset at VFIO close requires. The loop applies those two, refuses rather than booting with a
# path open, and leaves a driver it has no claim on alone.
GPU_BDF=0000:02:00.0
AUDIO_BDF=0000:02:00.1
SYSFS=${SYSFS_ROOT:-/sys}
GPU_PATH="$SYSFS/bus/pci/devices/$GPU_BDF"
AUDIO_PATH="$SYSFS/bus/pci/devices/$AUDIO_BDF"
PROTOCOL_BAD=""
driver_of() { local l; [ -L "$1/driver" ] || return 0; l=$(readlink "$1/driver"); printf '%s' "${l##*/}"; }
if [ ! -d "$GPU_PATH" ]; then
  PROTOCOL_BAD="no $GPU_BDF under $SYSFS/bus/pci/devices, so the card is not on this host"
else
  if [ -n "$(cat "$GPU_PATH/reset_method" 2>/dev/null)" ]; then
    printf '\n' | sudo tee "$GPU_PATH/reset_method" >/dev/null 2>&1 \
      && printf 'protocol: reset_method cleared on %s\n' "$GPU_BDF" \
      || printf 'protocol: %s refused the reset_method write\n' "$GPU_PATH/reset_method"
  fi
  if [ "$(driver_of "$AUDIO_PATH")" = "vfio-pci" ]; then
    printf 'none\n' | sudo tee "$AUDIO_PATH/driver_override" >/dev/null 2>&1
    printf '%s\n' "$AUDIO_BDF" | sudo tee "$AUDIO_PATH/driver/unbind" >/dev/null 2>&1 \
      && printf 'protocol: %s unbound from vfio-pci, so the device set is never wholly owned\n' "$AUDIO_BDF"
  fi
  if [ "$(driver_of "$GPU_PATH")" != "vfio-pci" ]; then
    PROTOCOL_BAD="$GPU_BDF is bound to $(driver_of "$GPU_PATH" || echo nothing); the guest cannot be given it"
  fi
  AUDIO_DRIVER=$(driver_of "$AUDIO_PATH")
  if [ "$AUDIO_DRIVER" = "vfio-pci" ]; then
    PROTOCOL_BAD="$AUDIO_BDF is still bound to vfio-pci after the unbind, so the bus reset at VFIO close remains open"
  elif [ -n "$AUDIO_DRIVER" ]; then
    PROTOCOL_BAD="$AUDIO_BDF is bound to $AUDIO_DRIVER; the protocol wants it driverless, and unbinding a driver this rig has no claim on is not this loop's act"
  fi
  RESET_METHOD=$(cat "$GPU_PATH/reset_method" 2>/dev/null)
  if [ -n "$RESET_METHOD" ]; then
    PROTOCOL_BAD="${PROTOCOL_BAD:+$PROTOCOL_BAD; }$GPU_BDF still reads reset_method $RESET_METHOD"
  fi
  if [ -n "$PROTOCOL_BAD" ]; then
    printf 'the protocol refuses the boot: %s\n' "$PROTOCOL_BAD" >&2
    printf 'the host configuration is a per-boot act and a reboot drops it; run these, then re-run this command:\n' >&2
    printf '  echo | sudo tee /sys/bus/pci/devices/%s/reset_method\n' "$GPU_BDF" >&2
    printf '  echo none | sudo tee /sys/bus/pci/devices/%s/driver_override\n' "$AUDIO_BDF" >&2
    printf '  echo %s | sudo tee /sys/bus/pci/devices/%s/driver/unbind\n' "$AUDIO_BDF" "$AUDIO_BDF" >&2
    exit 4
  fi
  printf 'protocol: every bus-reset path on %s is blocked and %s holds no driver\n' "$GPU_BDF" "$AUDIO_BDF"
  amend "protocol_reset_method=none" "protocol_audio_driver=${AUDIO_DRIVER:-none}"
fi
# host-protocol:end

# iommu-pages:begin
# This host's IOMMU rejects the 2 MB entries the kernel builds for it, and blocks the card's reads of
# guest memory behind them; boot 129 (2026-12-30) hung on one. Only `intel_iommu=on,sp_off` stops them.
if ! grep -q 'intel_iommu=[^ ]*sp_off' "${KERNEL_CMDLINE:-/proc/cmdline}"; then
  printf 'the boot is refused: the host kernel runs without intel_iommu=on,sp_off\n' >&2
  exit 4
fi
# iommu-pages:end

# The launcher's pre-start step (call/0035): the host acts on the card before QEMU is given it,
# because no in-guest path to a reset exists and VFIO drops the one the PCI core would try
# (call/0031). It runs past the guards and past prepare, so a run it refuses still names its own
# directory, and it finishes before anything holds the device. Its exit code is the whole verdict
# the loop needs, since the step owns the branch table: 0 the boot may start, 4 the card is dead,
# 5 the step could not act. The loop does not re-read the branch. That judgment belongs to the
# judge, and a second copy of a rule in a second script is how the two come to disagree.
STEP_LOG="$RIG/work/evidence/pre-start-reset.jsonl"
STEP_BEFORE=$(wc -l < "$STEP_LOG" 2>/dev/null || printf '0')
"$RIG/pre-start-reset.sh" --log "$STEP_LOG"
STEP_CODE=$?
[ "$STEP_CODE" -eq 0 ] || {
  printf 'the pre-start step refused the boot (exit %d), so nothing was started: the card state is unknown\n' "$STEP_CODE" >&2
  printf 'its own reason is in the last line of %s; clear the card and re-run this command\n' "$STEP_LOG" >&2
  exit 4
}
# The step appends exactly one line per launch, so the line after the count taken above is this
# launch's witness (call/0037). Carrying it into the run record is what keeps a stepped boot and
# a boot on carried state from being read as one another, and what lets a later reader name the
# branch, the actions and the card state a verdict rests on without the campaign log in hand.
python3 - "$STEP_LOG" "$STEP_BEFORE" "$RUN_JSON" <<'PY'
import hashlib, json, os, sys
log, before, out = sys.argv[1], int(sys.argv[2]), sys.argv[3]
try:
    lines = open(log, errors="replace").read().splitlines()
except OSError:
    raise SystemExit("no step log at %s" % log)
if before >= len(lines):
    raise SystemExit("the step log %s holds %d line(s); line %d would be this launch's"
                     % (log, len(lines), before + 1))
line = lines[before]
try:
    witness = json.loads(line)
except ValueError:
    raise SystemExit("step line %d of %s is not JSON" % (before + 1, log))
data = json.load(open(out))
data["pre_start_reset"] = witness
data["pre_start_reset_sha256"] = hashlib.sha256(line.encode("utf-8", "replace")).hexdigest()
data["pre_start_reset_log"] = os.path.abspath(log)
json.dump(data, open(out, "w"), indent=2, sort_keys=True)
print("step: branch %s, line %d of %s" % (witness.get("branch"), before + 1, log))
PY
WITNESS_CODE=$?
[ "$WITNESS_CODE" -eq 0 ] || {
  printf 'the step exited 0 but left no witness line, so this boot cannot be bound to a card state; nothing was started\n' >&2
  printf 'read its failure by running the step alone: %s/pre-start-reset.sh --log %s\n' "$RIG" "$STEP_LOG" >&2
  exit 4
}

# Guest memory must not be huge-page-backed while this VM runs: this host's VT-d rejects the
# VFIO domain PTEs built for THP-backed RAM as reason 0x0c, non-zero reserved fields, and the
# dropped DMA reads look like a wedged engine (call/0022). The policy is set for the boot and
# restored on every exit path, and a policy the loop cannot set stops the boot instead of
# confounding it.
THP=/sys/kernel/mm/transparent_hugepage/enabled
THP_SAVED=$(sed -E 's/.*\[([a-z]+)\].*/\1/' "$THP" 2>/dev/null || echo unknown)
if [ "$THP_SAVED" != never ] && [ -w "$THP" ]; then
  printf 'never\n' > "$THP" && printf 'thp: saved=%s set=never\n' "$THP_SAVED"
  trap 'printf "%s\n" "$THP_SAVED" > "$THP" 2>/dev/null || true' EXIT
elif [ "$THP_SAVED" != never ]; then
  sudo sh -c "printf 'never\n' > $THP" && printf 'thp: saved=%s set=never (sudo)\n' "$THP_SAVED"
  # echo piped through tee: an earlier form put printf escapes inside this single-quoted
  # string, where the shell strips them before printf runs, so the restore wrote garbage.
  trap 'echo "$THP_SAVED" | sudo tee "$THP" >/dev/null || true' EXIT
else
  printf 'thp: already never, restoring afterwards is skipped\n'
fi
if [ "$(sed -E 's/.*\[([a-z]+)\].*/\1/' "$THP" 2>/dev/null || echo unknown)" != never ]; then
  printf 'guest memory would be huge-page-backed: %s reads %s, and this VT-d rejects those PTEs (call/0022)\n' \
    "$THP" "$(cat "$THP" 2>/dev/null || printf 'unreadable')" >&2
  printf 'set it by hand and re-run: echo never | sudo tee %s\n' "$THP" >&2
  exit 4
fi
amend "thp_before=$THP_SAVED" "thp_set=never"

# The frames. QEMU has no console on this argv, so the only view of what the card drives is the
# GLKVM's HDMI input, and `feed-capture.py` is the tool that photographs it: it
# records the `<video>` element's own state beside every frame, so a later reader can tell a stream
# that ran from a picture that sat there. It needs the browser bridge and the credential, and the
# credential arrives only through the environment. Without it the run says so in its own record
# rather than leaving a reader to wonder whether a frame was missed or never asked for. The capture
# runs the whole hold: it used to stop once three frames carried signal, which is a rule for waiting
# on a card that has not woken up, and on 2026-12-07 it left a 600 s hold photographed only in its
# first minute, so the frames the verdict needed came from a second capture started by hand.
#
# It is started before the guest, and the guest waits for it. Both boots of 2026-12-08 were first
# photographed about 40 s after the guest started, with the miniport's file already open, so the
# window a console reading is judged on, the guest's first ten seconds, was never photographed. The
# capture writes `feed/ready` once its page and stream are live, the launcher records that time as
# `feed_started`, and only then starts the guest. A capture that has not armed in 60 s, or has died,
# does not hold the boot: the record says which, and `feed-capture.py <run> --audit` says afterwards
# whether the first frame preceded the guest.
FEED_PID=""
FEED_BROWSER=""
if [ -n "${GLKVM_PASS:-}" ]; then
  rm -rf /tmp/opencode/chrome-glkvm
  chromium --headless=new --remote-debugging-port=9222 --user-data-dir=/tmp/opencode/chrome-glkvm \
    --no-sandbox --disable-gpu --ignore-certificate-errors \
    --autoplay-policy=no-user-gesture-required about:blank >/tmp/opencode/chromium-glkvm.log 2>&1 &
  FEED_BROWSER=$!
  # A fixed sleep raced the DevTools port once already (2026-12-04 17:49Z), so wait for the endpoint.
  for _ in $(seq 1 30); do
    /usr/bin/python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9222/json/version', timeout=2).read()" >/dev/null 2>&1 && break
    sleep 1
  done
  rm -f "$RUN/feed/ready"
  /usr/bin/python3 "$RIG/feed-capture.py" "$RUN" "$((HOLD + 90))" --snapshot --ready-file "$RUN/feed/ready" \
    >"$RUN/feed-capture.log" 2>&1 &
  FEED_PID=$!
  for _ in $(seq 1 60); do
    [ -f "$RUN/feed/ready" ] && break
    kill -0 "$FEED_PID" 2>/dev/null || break
    sleep 1
  done
  if [ -f "$RUN/feed/ready" ]; then
    amend "frames=attempted" "feed_started=$(cat "$RUN/feed/ready")"
    printf 'feed: armed at %s, before the guest; the GLKVM feed is being photographed into %s/feed (pid %s)\n' \
      "$(cat "$RUN/feed/ready")" "$RUN" "$FEED_PID"
  else
    amend "frames=attempted" "frames_reason=the capture did not arm within 60 s, so the guest's first seconds may precede its first frame"
    printf 'feed: not armed within 60 s; the guest starts anyway and the record says so (%s/feed-capture.log)\n' "$RUN"
  fi
else
  amend "frames=unattempted" "frames_reason=GLKVM_PASS is not in the launcher's environment"
  printf 'feed: unattempted, GLKVM_PASS is not set; the run record says so\n'
fi

# The real interrupt state before the guest exists: the device's config space through sysfs and
# the host's VFIO INTx count, for the H-int witnesses (plan/0012). It stands outside the boot
# command's environment prefix: an earlier form put it inside, which dropped WORK, CHANNEL and the
# sockets and launched the guest on the default channel (2026-12-11).
intx_state before "$RUN/intx-before.json"

# The SMC access trace (plan/0012, approved 2026-12-13). --smc-trace gives QEMU's
# vfio_region_write trace a file inside the run directory; writes only, and the reason is
# named where the argument is appended in run-driver.sh. The assignment always rides the
# boot prefix, empty when the run was not asked to trace, so the boot command keeps one
# shape and an empty value switches nothing on.
SMC_TRACE_RUN=""
if [ -n "${SMC_TRACE:-}" ]; then SMC_TRACE_RUN="$RUN/vfio-trace.log"; fi

# plan/0012's launch path, the Wine-side branch: with the switch, the relay owns the run's
# KD socket from before the guest exists (a hand-started relay would hold a stale socket),
# and start-kd-host.sh starts ptyrelay.py and kd.exe detached beside the launcher.
KDIN_RUN="$RUN/kdin"
KD_LINK_RUN="${KD_LINK:-/tmp/com1}"
if [ "${KD_CLIENT:-}" = none ]; then
  KD_SOCK="$KD_SOCK" KD_LINK="$KD_LINK_RUN" KDIN="$KDIN_RUN" KDOUT="$RUN/kd-out.log" \
    KD_B="${KD_B:-}" LOGDIR="$RUN" "$RIG/start-kd-host.sh" || {
      printf 'the kd host refused to start; the run is abandoned before the boot\n' >&2
      exit 2; }
fi

KD_SOCK="$KD_SOCK" SEABIOS_LOG="$SEABIOS_LOG" KDC_LOG="$RUN/kdc-live.log" \
  KDC_MODULES="$RUN/modules.txt" KDC_CATCHES="$COLLECTOR_CATCHES" \
  WORK="$OVERLAY" CHANNEL="$RUN_CHANNEL" FORMAT=qcow2 CACHE=writeback GLINET=none \
  LOGDIR="$RUN" LOG="$RUN/driver-stage.log" SMC_TRACE="$SMC_TRACE_RUN" KD_CLIENT="$KD_CLIENT" \
  "$RIG/start-boot-detached.sh" || {
    printf 'the launcher refused to start; the overlay and the channel copy stay for inspection\n' >&2
    if [ -n "$FEED_PID" ]; then kill "$FEED_PID" 2>/dev/null || true; fi
    if [ -n "$FEED_BROWSER" ]; then kill "$FEED_BROWSER" 2>/dev/null || true; fi
    exit 2; }

BOOTED_AT=$(date +%s)
amend "started=$(date -u +%Y-%m-%dT%H:%M:%SZ)" "outcome=booting"
[ -z "${WINDOW_OPENED_BY:-}" ] || amend "window_opened_by=$WINDOW_OPENED_BY"

if [ -n "$SMC_TRACE_RUN" ]; then
  amend "smc_trace=attempted" "smc_trace_file=vfio-trace.log"
else
  amend "smc_trace=unattempted" "smc_trace_reason=the run was not asked to trace the SMC pair"
fi

# The card's registers, read while the guest holds. The instrument existed and nothing in this
# loop called it, so the pair's first boot (2026-12-08) ran six hundred seconds and left one read
# of the card, taken by hand thirty-two minutes after the guest had gone. The sampler takes the
# monitor's one connection once the guest's firmware has mapped the card's BARs and follows the
# schedule a hold of this length needs. Nothing else uses that connection in this launcher's
# boots: the composite stays off the bus (GLINET=none), and the shutdown request is sent after the
# sampler has been stopped below. A sampler that dies costs its own file and nothing of the boot.
HW_PID=""
for _ in $(seq 1 40); do [ -S "$RIG/mon.sock" ] && break; sleep 0.25; done
if [ -S "$RIG/mon.sock" ]; then
  mkdir -p "$RUN/hw-state"
  /usr/bin/python3 "$RIG/read-hw-state.py" --monitor "$RIG/mon.sock" --out "$RUN/hw-state/hold.txt" \
    --hold "$HOLD" >"$RUN/hw-state/hold.log" 2>&1 &
  HW_PID=$!
  printf 'hw-state: the card is read through the monitor, every second of the first ten, then slower (pid %s)\n' "$HW_PID"
  amend "hw_state=attempted" "hw_state_file=hw-state/hold.txt"
else
  printf 'hw-state: the monitor socket did not appear, so no register is read during this hold\n'
  amend "hw_state=unattempted" "hw_state_reason=the monitor socket never appeared"
fi

# The measurement window. A frame is attempted and, on this argv, always refused: there is no
# display device attached, so QEMU answers that it has no console to dump. That answer is now
# surfaced rather than swallowed, and load-verify.py reports the frame claim as unattempted rather
# than passing or failing it. What does bear on the display question is the module stream plus the
# captures the guest writes, and both are collected.
printf 'hold: %ss before the run is closed\n' "$HOLD"
# MIN_LIVE is what stops "the process is gone" from being recorded as "the guest shut itself down".
# A boot that dies in ten seconds, for any reason at all, has told the rig nothing, and labelling it
# a measured shutdown hands the grader a clean outcome for a run that never reached a session.
MIN_LIVE=120
printf 'live: the guest must last %ss before its own exit counts as a shutdown\n' "$MIN_LIVE"


ELAPSED=0
ENDED_EARLY=""
while [ "$ELAPSED" -lt "$HOLD" ]; do
  sleep 10
  ELAPSED=$((ELAPSED + 10))
  # live-watch.py leaves this file when the workload is finished or stuck; the ending stays the same.
  if [ -s "$RUN/end-hold" ] && [ "$ELAPSED" -ge "$MIN_LIVE" ]; then
    printf 'the hold ends at %ss: %s\n' "$ELAPSED" "$(cat "$RUN/end-hold")"
    amend "hold_ended_at=$ELAPSED"
    break
  fi
  if ! "$RIG/guest-running.sh" check >/dev/null; then
    if [ "$ELAPSED" -lt "$MIN_LIVE" ]; then
      ENDED_EARLY=1
      printf 'the guest vanished at %ss, before %ss: that is not a shutdown\n' "$ELAPSED" "$MIN_LIVE"
      printf 'the launcher said:\n'
      tail -6 "$RUN/run-driver-detached.log" 2>/dev/null | sed 's/^/  /'
    else
      printf 'the guest ended its own run at %ss\n' "$ELAPSED"
    fi
    break
  fi
  # The mid-boot sample reads the host's counter only, because the registration puts the config
  # reads before the boot and at a timeout. The wedge first blamed on a mid-boot config read
  # (2026-12-11) was the broken environment prefix (f934928, plan/0012), not the read.
  if [ "$ELAPSED" -eq 10 ]; then
    intx_state 10s "$RUN/intx-10s.json" --count-only
  fi
  if [ "$ELAPSED" -eq 60 ]; then
    intx_state 60s "$RUN/intx-60s.json" --count-only
  fi
  if [ "$((ELAPSED % 60))" -eq 0 ]; then
    printf 'hold: %ss of %ss\n' "$ELAPSED" "$HOLD"
  fi
done
# The hold's sampler gives up the monitor's one connection first. It writes each sample as it is
# taken, so stopping it here loses nothing, and the connection is free for the request.
if [ -n "$HW_PID" ]; then kill "$HW_PID" 2>/dev/null || true; wait "$HW_PID" 2>/dev/null || true; fi
# The end sample, while the guest still holds its IRQ line: after the guest exits the VFIO INTx
# line is released and the counter reads zero for a reason that has nothing to do with delivery.
intx_state end "$RUN/intx-end.json"
# The pass comparison dump (DUMP_AT_HOLD), at the same point the hangs are dumped: the guest is
# paused for the dump and resumed, so its own shutdown still follows and the run keeps its verdict.
if [ -n "${DUMP_AT_HOLD:-}" ] && [ -S "$RIG/mon.sock" ]; then
  /usr/bin/python3 "$RIG/monq.py" "stop" >/dev/null 2>&1 || true
  /usr/bin/python3 "$RIG/monq.py" "dump-guest-memory $RUN/pass-dump.elf" > "$RUN/dump.log" 2>&1 || true
  if [ -s "$RUN/pass-dump.elf" ]; then
    sha256sum "$RUN/pass-dump.elf" > "$RUN/pass-dump.sha256" 2>/dev/null || true
    amend "pass_dump=$RUN/pass-dump.elf" "pass_dump_sha256=$(cut -d' ' -f1 "$RUN/pass-dump.sha256" 2>/dev/null)"
  fi
  /usr/bin/python3 "$RIG/monq.py" "info registers -a" > "$RUN/pass-registers-paused.txt" 2>&1 || true
  /usr/bin/python3 "$RIG/monq.py" "info pic" > "$RUN/pass-pic.txt" 2>&1 || true
  /usr/bin/python3 "$RIG/monq.py" "info irq" > "$RUN/pass-irq.txt" 2>&1 || true
  /usr/bin/python3 "$RIG/monq.py" "cont" >/dev/null 2>&1 || true
  # The dump is 3.2 GB in the host's cache, and the guest's disk is on the same spindle. Written back behind the
  # shutdown request, it makes each of the guest's flushes ten times slower: boot 128 took 61 s (2026-12-30).
  SYNC_FROM=$(date +%s)
  sync -f "$RUN/pass-dump.elf" 2>/dev/null || true
  amend "dump_sync_seconds=$(( $(date +%s) - SYNC_FROM ))"
fi
if "$RIG/guest-running.sh" check >/dev/null; then
  if [ "$ENDING" = quit ]; then
    amend "end=quit"
    printf 'close: ending the guest with the monitor quit, no ACPI request\n'
    /usr/bin/python3 "$RIG/monq.py" quit >"$RUN/quit.out" 2>&1 || {
      printf 'the monitor refused the quit; the timeout will end the run instead\n' >&2
      cat "$RUN/quit.out" >&2; }
  else
    amend "end=powerdown"
    printf 'close: asking the machine to shut down through the monitor\n'
    /usr/bin/python3 "$RIG/monq.py" system_powerdown >"$RUN/powerdown.out" 2>&1 || {
      printf 'the monitor refused the close request; the timeout will end the run instead\n' >&2
      cat "$RUN/powerdown.out" >&2; }
  fi
fi

# What the shutdown does to the pipe, read through the same connection once the request has been
# sent: six samples, four seconds apart. On 2026-12-08 the one moment colour reached the panel
# was the logoff picture, eight seconds after this request, and no register was read of it. The
# guest usually ends first; the monitor goes with it, the read stops there, and it writes what
# it had.
if [ -S "$RIG/mon.sock" ] && "$RIG/guest-running.sh" check >/dev/null; then
  /usr/bin/python3 "$RIG/read-hw-state.py" --monitor "$RIG/mon.sock" --out "$RUN/hw-state/close.txt" \
    --samples 6 --interval 4 >"$RUN/hw-state/close.log" 2>&1 &
  printf 'hw-state: the card is read through the shutdown as well (pid %s)\n' "$!"
fi

# Whether the guest ended its own run, and how to stop one that will not, belong to
# guest-running.sh, so the rig holds one answer rather than a per-script copy.
if [ -n "$ENDED_EARLY" ]; then
  OUTCOME=ended-early
elif "$RIG/guest-running.sh" wait "$TIMEOUT"; then
  OUTCOME=measured-shutdown
else
  printf 'timeout after %ss: a guest that bugchecked cannot end its own run\n' "$TIMEOUT"
  # The registered timeout witness, before the kill: the screen, and two register reads a few
  # seconds apart so a halted CPU can be told from a spinning one. The screen is the feed's last
  # frame, not a framebuffer capture from QEMU: QEMU has no console on this argv, as the loop's own
  # test records, and feed-capture.py photographs the card's HDMI input every 20 s through the hold,
  # so the frame nearest the timeout is the hang's own picture. The disk's ntbtlog, setupapi and
  # SysEvent.Evt are collected by the read-back below.
  if [ -S "$RIG/mon.sock" ]; then
    intx_state timeout "$RUN/intx-timeout.json"
    last_frame=$(ls -1 "$RUN"/feed/frame-*.png 2>/dev/null | tail -1)
    if [ -n "$last_frame" ]; then
      amend "timeout_frame=$last_frame"
      printf 'witness: the screen at the timeout is %s\n' "$last_frame"
    else
      amend "timeout_frame=none" "timeout_frame_reason=the feed left no frame in this run"
      printf 'witness: no feed frame exists for this run, so the screen at the timeout is unrecorded\n'
    fi
    pkill -f 'read-hw-state.py.*close.txt' 2>/dev/null || true
    # The debugger break-in, through whichever client the run uses (plan/0012): the target's
    # KD engine polls, the break packet makes it break and hold. Through kdc.py the packet
    # rides the client's command file, and hold-all keeps the client from reading this break
    # as the kernel's boot breakpoint and stepping over it (measured 2026-12-12, dbg10).
    # Through the Wine-side host, the run's KD socket belongs to ptyrelay.py, and the break
    # is the four-hello packet itself, written to the relay's link and forwarded to the
    # guest; kd.exe takes its own context at break, so the ctx step is that branch's only.
    if [ "${KD_CLIENT:-}" = none ]; then
      printf '\142\142\142\142' > "${KD_LINK_RUN:-/tmp/com1}" 2>/dev/null || true
      # The kd command set's evidence, inside the break-to-dump window: the capture kills
      # the attached (stalled) kd.exe, relaunches one kd.exe with the -c command script
      # against the held target, and returns when its output is written.
      KD_OUT="$RUN/kd-hang.txt" "$RIG/kd-hang-capture.sh" 2>/dev/null || true

    else
      touch "$RIG/hold-all" 2>/dev/null || true
      printf 'break\n' > "$RIG/cmd" 2>/dev/null || true
      sleep 5
      printf 'ctx\n' > "$RIG/cmd" 2>/dev/null || true
      sleep 5
    fi
    # Halted or spinning, before the pause: every vCPU, twice.
    /usr/bin/python3 "$RIG/monq.py" "info registers -a" > "$RUN/timeout-registers-1.txt" 2>&1 || true
    sleep 3
    /usr/bin/python3 "$RIG/monq.py" "info registers -a" > "$RUN/timeout-registers-2.txt" 2>&1 || true
    # The memory dump for the offline thread analysis, with the guest paused and hashed
    # (plan/0012). The same paused state gives the register set, the PIC and the IRQ lines.
    /usr/bin/python3 "$RIG/monq.py" "stop" >/dev/null 2>&1 || true
    /usr/bin/python3 "$RIG/monq.py" "dump-guest-memory $RUN/hang-dump.elf" > "$RUN/dump.log" 2>&1 || true
    if [ -s "$RUN/hang-dump.elf" ]; then
      sha256sum "$RUN/hang-dump.elf" > "$RUN/hang-dump.sha256" 2>/dev/null || true
      amend "hang_dump=$RUN/hang-dump.elf" "hang_dump_sha256=$(cut -d' ' -f1 "$RUN/hang-dump.sha256" 2>/dev/null)"
      printf 'dump: the guest memory is %s\n' "$RUN/hang-dump.elf"
    else
      amend "hang_dump=none" "hang_dump_reason=the monitor produced no ELF"
      printf 'dump: the memory dump did not appear; the record says so\n'
    fi
    /usr/bin/python3 "$RIG/monq.py" "info registers -a" > "$RUN/timeout-registers-paused.txt" 2>&1 || true
    /usr/bin/python3 "$RIG/monq.py" "info pic" > "$RUN/timeout-pic.txt" 2>&1 || true
    /usr/bin/python3 "$RIG/monq.py" "info irq" > "$RUN/timeout-irq.txt" 2>&1 || true
    rm -f "$RIG/hold-all" 2>/dev/null || true
  fi
  "$RIG/guest-running.sh" stop
  OUTCOME=timeout-killed
fi
amend "ended=$(date -u +%Y-%m-%dT%H:%M:%SZ)" "outcome=$OUTCOME" "lived_seconds=$ELAPSED" \
  "crash_suspected=$([ "$OUTCOME" = timeout-killed ] || [ "$OUTCOME" = ended-early ] && echo true || echo false)"
# How many register samples the hold and the shutdown left, so a reader of the record need not
# open the files to know whether the card was asked anything during the run.
for part in hold close; do
  n=0
  [ -f "$RUN/hw-state/$part.txt" ] && n=$(grep -c '^sample$' "$RUN/hw-state/$part.txt")
  amend "hw_state_${part}_samples=$n"
done

# The collector has nothing left to read once the guest is gone, and leaving it alive poisons the
# next run for the reason this script refuses one at the start.
"$RIG/kdc-running.sh" stop || true

# The feed photographer stops with the guest. A frame of an empty panel after the shutdown is not
# evidence about the session, and a browser left holding the DevTools port would collide with the
# next run. The binding is done by the capture tool itself, from its ledger, so the name the verdict
# reads is decided in one file.
if [ -n "$FEED_PID" ]; then
  kill "$FEED_PID" 2>/dev/null || true
  wait "$FEED_PID" 2>/dev/null || true
  [ -n "$FEED_BROWSER" ] && kill "$FEED_BROWSER" 2>/dev/null || true
  if /usr/bin/python3 "$RIG/feed-capture.py" "$RUN" --bind-snapshot >"$RUN/feed-bind.log" 2>&1; then
    amend "frames=bound"
  else
    amend "frames=none" "frames_reason=$(tail -1 "$RUN/feed-bind.log" 2>/dev/null | tr -d '\n' | cut -c1-90)"
  fi
  printf 'feed: %s\n' "$(tail -1 "$RUN/feed-bind.log" 2>/dev/null)"
fi

# The protocol's after-exit check, the act it asks for once QEMU is gone. vfio-pci saves and restores
# the BARs around a VM run, and a card whose BARs have stopped decoding reads dead at the next boot's
# step, which is how this campaign lost one. The check is read-only, runs while the machine is gone,
# and its answer is recorded beside the run so a later reader sees the card's state at the moment the
# guest let go.
if sudo python3 "$RIG/bar-check.py" --dry-run --out "$RUN/bar-check-after-exit.json" 2>"$RUN/bar-check-after-exit.err"; then
  amend "bars_after_exit=agree"
else
  amend "bars_after_exit=disagree"
  printf 'bars: the registers no longer agree with the kernel map after the run; read %s\n' \
    "$RUN/bar-check-after-exit.json" >&2
fi

# iommu-faults:begin
# Reads or writes of the card that the host's IOMMU blocked during this boot. The kernel logs a few and
# counts the rest as suppressed, so the figure is both. A log that cannot be read is not a zero.
if sudo journalctl -k --no-pager --since "@$BOOTED_AT" > "$RUN/host-kernel.log" 2>/dev/null; then
  IOMMU_FAULTS=$(awk '/DMAR: \[DMA .*0000:02:00\.0/ {n++} /dmar_fault: [0-9]+ callbacks/ {
    for (i = 1; i < NF; i++) if ($i == "dmar_fault:") n += $(i + 1)} END {print n + 0}' "$RUN/host-kernel.log")
else
  IOMMU_FAULTS=unread
fi
amend "iommu_faults=$IOMMU_FAULTS"
printf 'iommu: %s blocked accesses\n' "$IOMMU_FAULTS"
# iommu-faults:end

# A bugcheck is a crash even when the machine later shuts down cleanly. The contract used to infer
# crashes from how the run ended, so two boots whose guests double-faulted inside the display driver
# and rebooted before the hold expired read as `measured-shutdown` with `crash_suspected=false`, while
# their own collector logs held `*** Fatal System Error`. The kernel's last words on the debugger wire
# decide it now, and the signature is recorded beside the flag so a reader can check it.
if CRASH=$(python3 "$RIG/crash-signature.py" "$RUN/kdc-detached.log" 2>/dev/null); then
  amend "crash_suspected=true" "crash_signature=$CRASH"
  printf 'crash: the guest crashed: %s\n' "$CRASH"
fi

# The read-back. The overlay is the run's record, so it is attached read-only, on a device that is
# free, with the format named rather than probed: reading evidence out of an image must not be able
# to change it. Timestamps are preserved, because "is this file from this boot or inherited from
# the golden" is a question answered by mtime, and it is the question that cost this campaign a
# diagnosis.
nbd_free() {
  local dev
  for dev in $(seq 0 15); do
    [ -b "/dev/nbd$dev" ] || continue
    if ! sudo fuser -s "/dev/nbd$dev" 2>/dev/null; then
      printf '/dev/nbd%s' "$dev"
      return 0
    fi
  done
  return 1
}

collect() {
  local M=/tmp/opencode/experiment-evidence NBD DEV
  NBD=$(nbd_free) || { printf 'every nbd device is busy\n' >&2; return 1; }
  sudo modprobe nbd max_part=8 || return 1
  sudo qemu-nbd -r -f qcow2 -c "$NBD" "$OVERLAY" || return 1
  DEV="$NBD"
  sudo mkdir -p "$M"
  if ! sudo mount -o ro "${NBD}p1" "$M"; then
    printf 'the overlay has no first partition to read evidence from\n' >&2
    sudo qemu-nbd -d "$DEV" || true
    return 1
  fi
  TREE="$M" "$0" --list-evidence "$M" | tee "$RUN/evidence-list.txt"
  mkdir -p "$RUN/evidence"
  : > "$RUN/evidence/MANIFEST.tsv"
  printf 'path\tsha256\tmtime_utc\n' >> "$RUN/evidence/MANIFEST.tsv"
  while read -r rel state _; do
    printf 'evidence: %s %s\n' "$rel" "$state"
    [ "$state" = present ] || continue
    [ -f "$M/$rel" ] || continue
    mkdir -p "$RUN/evidence/$(dirname "$rel")"
    sudo cp -p "$M/$rel" "$RUN/evidence/$rel"
    sudo chown "$(id -u):$(id -g)" "$RUN/evidence/$rel"
    printf '%s\t%s\t%s\n' "$rel" \
      "$(sha256sum "$RUN/evidence/$rel" | cut -d' ' -f1)" \
      "$(date -u -r "$RUN/evidence/$rel" +%Y-%m-%dT%H:%M:%SZ)" >> "$RUN/evidence/MANIFEST.tsv"
    printf 'collected %s\n' "$rel"
  done < "$RUN/evidence-list.txt"
  sync
  sudo umount "$M"
  sudo qemu-nbd -d "$DEV"
  amend "evidence_manifest=$RUN/evidence/MANIFEST.tsv"
}

if collect; then
  amend "evidence=collected"
else
  printf 'evidence collection failed; the overlay is kept for inspection\n' >&2
  amend "evidence=collection-failed"
fi

# The H-skip instrument: the SMC SRAM after the guest, pass or fail, read-only. The XP
# guest's own SMC image is the Catalyst donor its driver's slot carries.
if [ -f "$RIG/fixtures/graft/donor-smc-win7-14.4.bin" ]; then
  sudo -n python3 -I "$RIG/hawaii_cfg_reset.py" smc-sram --smc-addr 0x20000 --smc-bytes 0x20000 \
    --smc-compare "$RIG/fixtures/graft/donor-smc-win7-14.4.bin" \
    --smc-raw "$RUN/smc-after.bin" --out "$RUN/smc-after.json" > "$RUN/smc-after.stdout.json" 2> "$RUN/smc-after.err" \
    || printf 'smc-after: the read did not complete; see smc-after.err\n' >&2
fi

printf 'run directory: %s\n' "$RUN"
printf 'outcome: %s\n' "$OUTCOME"

# The kd host is this run's: the relay holds the run's socket and kd.exe holds its COM1,
# so leaving either alive would refuse the next run's launch (measured, kd-cycle-02).
if [ "${KD_CLIENT:-}" = none ]; then
  pkill -f "$RIG/kdrun.sh" 2>/dev/null || true
  pkill -f "$RIG/ptyrelay.py" 2>/dev/null || true
  rm -f /tmp/com1
fi

# The run's own contract, derived from the evidence this boot left behind. It is a file rather than
# a heredoc because every field in it is a claim, and a claim a test cannot call is a claim no later
# session can re-derive. `pp_verdict.py`, the campaign's strict PowerPlay grader, refuses to answer
# unless a run record carries eight named fields, which is exactly the shape of temptation that turns
# into typing constants and moving on.
python3 "$RIG/run_contract.py" "$RUN_JSON" "$RUN" "$NONCE" "$OUTCOME" ||
  printf 'the run could not write its own contract; its record is incomplete\n' >&2

printf 'grade it: ./load-verify.py --run %s\n' "$RUN"
