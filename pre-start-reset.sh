#!/usr/bin/env bash
# The launcher's pre-start step: read the card, take the branch, act, and log every run
# (plan/0011#put-the-reset-in-the-launcher-s-pre-start-path).
#
# The decision tree is the reviewer's, in the reviewer's order:
#
#   dead path                    refuse the boot; nothing is retried
#   not posted                   boot directly (call/0038)
#   clock on, PC in the ROM      refuse: the SMC sits in the boot ROM and carries no image (X1, X1-O)
#   clock off                    smc-start, then the write if firmware came back
#   smc-start without firmware   refuse: there is no image to restart
#   clock on, firmware run       the write (X6 and X6-O)
#
# The write is `reset --scope gfx`, untraced, which is the command the six acting runs, the acceptance
# gate and all four rescues used. It is untraced on purpose: the tool holds 250 ms between the trigger
# and its SMC halt, and that gap is what lets the executor finish. The patched quirk halts within
# microseconds of the same trigger and reports `changed=0 of 8` on a card that does clear, which is
# the reading §5 of the findings gives (plan/0011-amdgpu-vm-path/research/reset-gate/
# reset-executor-findings.md). No sentinel marks are written here, so nothing can be left marked for
# the next boot.
#
# The `tool` field names the tool driven, not the command line: the flags are visible in `actions`.
#
# One line is appended to the log per run, whether or not anything was written: the branch, the state
# read before and after, each command with its exit code, the milliseconds since the SMC was halted,
# and the pins the step ran under.
#
# Usage: pre-start-reset.sh [--sysfs-root DIR] [--log FILE]
# Exit: 0 the boot may start, 4 the card is dead, 5 the step could not act.
#
# The host suspend is forbidden outright and retired from this step (2026-12-06, the operator's
# decision: the machine is shared). No branch puts it to sleep. A card the step cannot prepare is
# refused at 5, and the refusal names the one recovery the protocol keeps: a cold boot with the PSU
# off for 30 s, so standby power drains. The suspend was the fallback for a card whose SMC sits in
# the boot ROM, which carries no image to restart, and for a reset the completion witnesses say never
# finished; both now stop the campaign where they are.
#
# Two state classes are repaired here before anything else looks at the card, because both of them read as a
# healthy card to a casual check and both make every boot fail.
#
#   Config alive, BAR dead. The BAR registers lose the values the kernel assigned (BAR0 and BAR2 high dwords,
#   BAR5) and the function stops claiming its regions, so every read is rejected as an unsupported request.
#   bar-check.py compares them against the resource map and restores them with decode off and on. Recorded
#   2026-12-05, and the same signature is in the campaign's log for 2026-12-03.
#
#   Engine init failure with fresh scratch apart from BIOS_SCRATCH_6 bit 4. The card reads posted with clock
#   and firmware running, the BARs agree, and every guest boot times out an engine ring test with -110, the
#   engine moving between boots. Restoring BIOS_SCRATCH_6 to 0x20001010 followed by the full step and a boot
#   was the rescue: recorded 2026-12-05 as I1.
set -uo pipefail
cd "$(dirname "$0")"
LOG=work/evidence/pre-start-reset.jsonl
SYSROOT=
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --sysfs-root) SYSROOT=$2; ARGS+=(--sysfs-root "$2"); shift 2;;
    --log) LOG=$2; shift 2;;
    --reset) RESET_MODE=$2; shift 2;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2;;
  esac
done

# The reset mode: the default is the production step, byte-identical to the branch table below.
# `--reset baco` (or PRE_START_RESET_MODE=baco, which the launchers pass through their environment)
# is the universal reset the reviewer registered; it runs the same sequence for every card state
# and leaves the branch table untouched as its fallback. The name is not PRE_START_RESET: the
# Linux reference launcher owns that variable for its `--pre-start-reset` flag and sets it to 1.
RESET_MODE=${PRE_START_RESET_MODE:-${RESET_MODE:-legacy}}
case "$RESET_MODE" in
  legacy|baco|baco-halt|passive) ;;
  *) printf 'unknown reset mode: %s (legacy, baco, baco-halt or passive)\n' "$RESET_MODE" >&2; exit 2;;
esac
STEP_T0=$(date -u +%Y-%m-%dT%H:%M:%SZ)
export PRE_START_T0=$STEP_T0

# Real hardware needs root; a fake tree does not, and the tests and the dryrun must not prompt.
# PRE_START_TOOL names the tool to drive, which is how a test substitutes one whose smc-start fails.
TOOL_PATH=${PRE_START_TOOL:-hawaii_cfg_reset.py}
if [ -n "$SYSROOT" ]; then TOOL=(python3 -I "$TOOL_PATH"); else TOOL=(sudo python3 -I "$TOOL_PATH"); fi
# The scratch dir follows TMPDIR, so the tests and CI can run the step wherever the runner puts
# the temp tree; the probes and reports live only here, and the one durable record is the log line.
WORK=$(mktemp -d "${TMPDIR:-/tmp}/pre-start.XXXXXX")
# The register list the sentinels come from, the one sentinel the completion poll reads, and a seam so a
# test can bound the sample window instead of waiting out the real 2 s.
REGS=${PRE_START_REGS:-regs-sentinel.json}
SENTINEL=${PRE_START_SENTINEL:-SCRATCH_REG0}
COMPLETE_MS=${PRE_START_COMPLETE_MS:-2000}
# Brief v4's two window modes, and the switch that turns the witness loop on at all. Off, the sequence is
# the one the acceptance run used, so an older row stays reproducible.
WATCH=${PRE_START_WATCH:-0}
# Boot-only: a boot that must not write. A ladder row's judged boot has to be its first boot and still carry the
# step line the judge needs (call/0037), and a health boot has to avoid the stale-posting trap: the card is
# released with smc-start if its clock is off, and no reset is written.
BOOT_ONLY=${PRE_START_BOOT_ONLY:-0}
# The ladder's instrument, inside the step, so a ladder row is the step's own reset: the three permitted reads for
# the hold, a pattern test after the halt, and the line carrying both. That keeps the reviewer's rule (every boot
# follows the full step) and the row design (the judged boot is the row's first boot) at the same time.
RUNG=${PRE_START_RUNG:-0}
# Where a rung's snapshots go, so the row can diff its depth outside the window. Empty on an ordinary boot.
SNAP_DIR=${PRE_START_SNAP_DIR:-}
# The production hold: fifty milliseconds, ten times the measured one-millisecond floor on the after-pass path and
# fifty times the registered five, with the rescue path equivalent at one. Registered before it was applied; the
# line records the interval actually measured, so the hold in force and the wait achieved are both on the record.
HOLD=${PRE_START_HOLD:-fixed:50}
COMPLETED=""
ACTIONS=$WORK/actions.tsv
: > "$ACTIONS"

run_tool() {   # run_tool <name> <mode and options...>; sets CODE and REPORT
  local name=$1; shift
  CODE=0; REPORT=$WORK/$name.json
  "${TOOL[@]}" "$@" "${ARGS[@]}" --label "pre-start-$name" --out "$REPORT" >/dev/null 2>"$WORK/$name.stderr" || CODE=$?
  printf '%s\t%s\n' "$*" "$CODE" >> "$ACTIONS"
}

field() {      # field <report> <key>: the tool's own field, dotted for a nested one, or empty
  python3 -c 'import json,sys
try:
    v = json.load(open(sys.argv[1]))
except Exception:
    raise SystemExit
for part in sys.argv[2].split("."):
    if not isinstance(v, dict):
        v = None
        break
    v = v.get(part)
print("" if v is None else v)' "$1" "$2" 2>/dev/null
}

finish() {     # finish <branch> <exit-code>
  python3 - "$LOG" "$1" "$2" "$WORK" "$ACTIONS" "$TOOL_PATH" >> "$WORK/log.stderr" 2>&1 <<'PY'
import json, os, subprocess, sys, time
log, branch, code, work, actions, tool = sys.argv[1:7]

def read(name):
    p = os.path.join(work, name)
    return json.load(open(p)) if os.path.exists(p) else {}

def state(rep):
    if not rep:
        return None
    smc = rep.get("smc") or {}
    keys = ("mmio_live", "posted", "config_id_after", "config_memsize", "asic_init_complete")
    out = {k: rep.get(k) for k in keys}
    for k in ("smc_clock_on", "smc_firmware", "smc_dead_index", "smc_pc_c"):
        out[k] = rep.get(k, smc.get(k))
    return out

def s3_save():
    """The fresh save taken before a suspend, or None when no suspend ran.

    A change in the BAR registers across a resume is what a corrupt save looks like; a change with no power
    event is what a device-side write looks like. The timestamp and the runtime status are the attribution.
    """
    if not os.environ.get("S3_SAVED_AT"):
        return None
    def load(name):
        path = os.path.join(work, name)
        return json.load(open(path)) if os.path.exists(path) else None
    return {"at": os.environ.get("S3_SAVED_AT"),
            "runtime_before": os.environ.get("S3_RUNTIME_BEFORE"),
            "runtime_after": os.environ.get("S3_RUNTIME_AFTER"),
            "bars_before": load("s3-bars-before.json"), "bars_after": load("s3-bars-after.json")}


before = read("before.json")
res = read("reset.json")
after = read("after.json") if os.path.exists(os.path.join(work, "after.json")) else before
acts = []
for line in open(actions):
    cmd, _, exit_code = line.rstrip("\n").partition("\t")
    acts.append({"cmd": cmd, "exit": int(exit_code or 1)})
commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
halted_ms = int((time.time() - os.path.getmtime(os.path.join(work, "reset.json"))) * 1000) \
    if os.path.exists(os.path.join(work, "reset.json")) else None
entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "branch": branch,
         "exit": int(code), "before": state(before), "actions": acts, "after": state(after),
         "poll_ffffffff_reads": (res.get("poll") or {}).get("ffffffff_reads"),
         "scope_at_write": res.get("scope_at_write"), "forced_over": res.get("forced_over"),
         "completion": res.get("completion"), "sentinel": os.environ.get("PRE_START_SENTINEL") or "SCRATCH_REG0",
         "completion_ms": (res.get("completion_watch") or {}).get("completion_ms"),
         "witnesses_completed": (res.get("completion_watch") or {}).get("witnesses_completed"),
         "witnesses_with_signal": (res.get("completion_watch") or {}).get("witnesses_with_signal"),
         "completed": (res.get("completion_watch") or {}).get("completed"),
         "hold": (res.get("completion_watch") or {}).get("hold"),
         "watch": os.environ.get("PRE_START_WATCH") or "0",
         # The row carries its own witnesses. The step's reports sit in a temp dir the run does not keep,
         # so naming the directory and copying the per-witness values is what makes the line a witness by
         # itself: depth and timing both read out of here, with no second file to guess at.
         "work_dir": work,
         "first_sample_us": (res.get("completion_watch") or {}).get("first_sample_us"),
         "witnesses_early": (res.get("completion_watch") or {}).get("witnesses_early"),
         "completion_measured_ms": (res.get("completion_watch") or {}).get("completion_measured_ms"),
         "completion_bound": (res.get("completion_watch") or {}).get("completion_bound"),
         "completion_witnesses": [{k: w.get(k) for k in ("id", "name", "signal", "before", "early_ms",
                                                         "first_change_ms", "final")}
                                  for w in (res.get("completion_watch") or {}).get("witnesses", [])],
         "halted_ms": halted_ms, "tool": tool, "rig_commit": commit,
         "bar_check": (lambda p: (json.load(open(p)) if os.path.exists(p) else None))(os.path.join(work, "bar-check.json")),
         "rung": os.environ.get("PRE_START_RUNG") or "0",
         "write_to_halt_us": (res.get("write_to_halt_us") if isinstance(res, dict) else None),
         "smc_image": (lambda p: (json.load(open(p)).get("smc_image") if os.path.exists(p) else None))
                      (os.path.join(work, "smc-image.json")),
         "rung_watch": (res.get("rung_watch") if isinstance(res, dict) else None),
         "pattern_test": (res.get("pattern_test") if isinstance(res, dict) else None),
         "boot_only": os.environ.get("PRE_START_BOOT_ONLY") or "0",
         "started": os.environ.get("PRE_START_T0"),
         "baco": read("extra.json") or None,
         "s3_save": s3_save()}
os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
with open(log, "a") as f:
    f.write(json.dumps(entry, sort_keys=True) + "\n")
print("branch=%s exit=%s before=%s after=%s" % (
    branch, code, json.dumps(state(before)), json.dumps(state(after))))
PY
  cat "$WORK/log.stderr" >&2
}

# The decode check, first, before anything reads the card. A device whose BAR registers lost the kernel's
# assignment answers all-ones at every offset and reads as dead; bar-check compares them against the resource
# map and puts them back, which is the rung that restored this card on 2026-12-05.
BAR_CHECK=0
bar_check() {   # bar_check <report name>: compare and restore, naming the report in the work dir
  BAR_CHECK=0
  [ -f bar-check.py ] || return 0
  local out=$1
  if [ -n "$SYSROOT" ]; then
    python3 -I bar-check.py --out "$WORK/$out" --sysfs-root "$SYSROOT" > "$WORK/$out.txt" 2>&1
  else
    sudo python3 -I bar-check.py --out "$WORK/$out" > "$WORK/$out.txt" 2>&1
  fi
  BAR_CHECK=$?
  cat "$WORK/$out.txt" >&2
}

# The SMC image check, before any smc-start. D3 could not compare the SRAM with hawaii_smc.bin (no alignment), so
# what is checked is what can be: the region answers, answers the same way twice, and is neither all-zero nor
# all-ones. A card with no image, or a dead index path, refuses the release instead of running whatever is there.
IMAGE_OK=no
smc_image_check() {
  if [ -f hawaii_cfg_reset.py ]; then
    "${TOOL[@]}" smc-image "${ARGS[@]}" --out "$WORK/smc-image.json" >/dev/null 2>&1 || true
    IMAGE_OK=$(python3 -c '
import json, sys
try:
    d = (json.load(open(sys.argv[1])) or {}).get("smc_image") or {}
except Exception:
    d = {}
ok = d.get("stable") and not d.get("blank_zero") and not d.get("blank_ones")
print("yes" if ok else "no")' "$WORK/smc-image.json" 2>/dev/null)
  fi
}

# The universal reset (`--reset baco`). Every start runs this sequence whatever state the card is
# in: identity and forensics, the BAR rewrite, the BACO cycle, the verify, then the boot. The branch
# table below stays the fallback, and it is reached only from the stuck-cycle path here or from the
# default mode.
read_aer() {   # read_aer <tag>: the card's and the root port's AER lines, saved whole
  local tag=$1
  : > "$WORK/aer-$tag.txt"
  if [ -n "$SYSROOT" ]; then
    printf 'skipped: fake tree\n' > "$WORK/aer-$tag.txt"
    return 0
  fi
  { sudo lspci -vvvxxx -s 0000:02:00.0; sudo lspci -vvvxxx -s 0000:00:01.1; } > "$WORK/lspci-$tag.txt" 2>/dev/null || true
  grep -E 'UESta|CESta|CorrErr|FatalErr' "$WORK/lspci-$tag.txt" > "$WORK/aer-$tag.txt" 2>/dev/null || true
}

audio_state() {   # audio_state <tag>: the .1 function's config digest, driver and power state
  local tag=$1
  local py=(python3)
  [ -z "$SYSROOT" ] && py=(sudo python3)
  "${py[@]}" - "$SYSROOT" > "$WORK/audio-$tag.json" <<'PY'
import hashlib, json, os, sys
root = sys.argv[1] if len(sys.argv) > 1 else ""
base = os.path.join(root, "sys/bus/pci/devices/0000:02:00.1") if root else "/sys/bus/pci/devices/0000:02:00.1"
out = {"present": os.path.isdir(base)}
if out["present"]:
    try:
        out["config_sha256"] = hashlib.sha256(open(os.path.join(base, "config"), "rb").read(64)).hexdigest()
    except OSError:
        out["config_sha256"] = None
    try:
        out["driver"] = os.path.basename(os.readlink(os.path.join(base, "driver")))
    except OSError:
        out["driver"] = None
    try:
        out["power_state"] = open(os.path.join(base, "power_state")).read().strip()
    except OSError:
        out["power_state"] = None
print(json.dumps(out, sort_keys=True))
PY
}

baco_verify() {   # the post-cycle predicate, written to verify.json; arg 1 = require halt
  python3 - "$WORK" "${1:-0}" <<'PY'
import json, os, sys
work = sys.argv[1]
def rd(n):
    p = os.path.join(work, n)
    try: return json.load(open(p))
    except Exception: return {}
pre, post, after, before = rd("pre.json"), rd("post.json"), rd("after.json"), rd("before.json")
def reg(snap, name):
    e = (snap.get("regs") or {}).get(name) or {}
    return e.get("value")
want = {"VM_CONTEXT0_CNTL": "0x00fffed8", "CRTC_CONTROL": "0x00400110",
        "MC_SEQ_SUP_CNTL": "0x00000000", "MC_VM_FB_LOCATION": "0x00000000",
        "CP_RB0_WPTR": "0x00000000"}
core = {k: reg(post, k) for k in want}
core_ok = all(core[k] == want[k] for k in want)
bif_pre, bif_post = pre.get("bif_reset_en"), post.get("bif_reset_en")
bif_ok = bif_pre == bif_post == "0xabc906d8"
scratch_ok = after.get("asic_init_complete") is False
bars = rd("bar-check-after.json") or rd("bar-check.json")
bars_ok = True if not bars else (bool(bars.get("checked")) and (not bars.get("broken") or bool(bars.get("fixed"))))
ab, aa = rd("audio-before.json"), rd("audio-after.json")
audio_ok = (not aa.get("present")) or (aa.get("driver") is None and (not ab.get("present") or ab.get("config_sha256") == aa.get("config_sha256")))
require_halt = len(sys.argv) > 2 and sys.argv[2] == "1"
halted_ok = after.get("smc_clock_on") is False
ok = bool(core_ok and bif_ok and scratch_ok and bars_ok and audio_ok and after.get("mmio_live") is True
          and (halted_ok if require_halt else True))
out = {"ok": ok, "core_fresh": core_ok, "core": core, "bif_kept": bif_ok,
       "smc_halted": halted_ok, "smc_clock_on": after.get("smc_clock_on"),
       "bif": {"before": bif_pre, "after": bif_post}, "scratch_clear": scratch_ok,
       "bars": bars_ok, "audio": audio_ok, "audio_before": ab, "audio_after": aa,
       "smc_pc": {"before": before.get("smc_pc_c"), "after": after.get("smc_pc_c")}}
json.dump(out, open(os.path.join(work, "verify.json"), "w"), indent=1, sort_keys=True)
print("verify ok=%s core=%s bif=%s scratch=%s bars=%s audio=%s" % (ok, core_ok, bif_ok, scratch_ok, bars_ok, audio_ok))
PY
}

baco_extra() {   # everything the row's record needs, written to extra.json and carried in the line
  python3 - "$WORK" <<'PY'
import json, os, sys
work = sys.argv[1]
def rd(n):
    p = os.path.join(work, n)
    try: return json.load(open(p))
    except Exception: return None
def txt(n):
    p = os.path.join(work, n)
    try: return open(p).read()
    except Exception: return None
b = rd("baco.json") or {}
out = {"aer_before": txt("aer-before.txt"), "aer_after": txt("aer-after.txt"),
       "audio_before": rd("audio-before.json"), "audio_after": rd("audio-after.json"),
       "verify": rd("verify.json"),
       "baco": {"verdict": b.get("verdict"), "caps_before": b.get("caps_before"),
                "caps_after": b.get("caps_after"), "in_baco_before": b.get("in_baco_before"),
                "in_baco_after": b.get("in_baco_after"), "stages": b.get("stages"),
                "pwrgood_watch": b.get("pwrgood_watch"), "pwrgood_waits": b.get("pwrgood_waits")},
       "halt": rd("halt.json"),
       "fallback_rescued": os.environ.get("PRE_START_FALLBACK_RESCUED") or "False"}
json.dump(out, open(os.path.join(work, "extra.json"), "w"), indent=1, sort_keys=True)
PY
}

baco_start() {
  # 1. identity and forensics
  run_tool before probe
  case $CODE in 3) finish dead-card 4; return 4;; esac
  case "$(field "$REPORT" config_id_after)" in ffff:ffff|ffff*) finish dead-card 4; return 4;; esac
  read_aer before
  run_tool pre snap --regs regs-hawaii.json
  # 2. the BAR rewrite, before the cycle because BACO drives BAR5
  bar_check bar-check.json
  run_tool before probe
  run_tool pre snap --regs regs-hawaii.json
  audio_state before
  if [ "$(field "$WORK/pre.json" mmio_live)" != "True" ]; then
    baco_extra
    finish baco-bar-dead 5
    return 5
  fi
  # 3. the cycle, with the already-offline state exited first
  run_tool baco baco --baco-action cycle
  if [ "$(field "$WORK/baco.json" in_baco_before)" = "True" ]; then
    run_tool baco-exit baco --baco-action exit
    run_tool baco baco --baco-action cycle
  fi
  if [ "$CODE" -eq 3 ]; then finish dead-card 4; return 4; fi
  local completed=$(field "$WORK/baco.json" verdict.baco_completed)
  local inb=$(field "$WORK/baco.json" in_baco_after)
  local cntl=$(field "$WORK/baco.json" caps_after.baco_cntl)
  if [ "$completed" != "True" ] || [ "$inb" != "False" ] || [ "$cntl" != "0x00001f84" ]; then
    # BACO stuck: the fallback is smc-start and the 0x7c write, and its rescue is recorded
    BRANCH=baco-fallback
    run_tool fallback-smc-start smc-start
    run_tool fallback-mark snap --mark --tier2 --regs "$REGS"
    if [ "$WATCH" = 1 ]; then
      run_tool fallback-reset reset --scope gfx --regs "$REGS" --completion-watch --hold "$HOLD"
    else
      run_tool fallback-reset reset --scope gfx --regs "$REGS" --complete "$SENTINEL" --complete-ms "$COMPLETE_MS"
    fi
    local rcode=$CODE
    run_tool fallback-unmark unmark --pre "$WORK/fallback-mark.json" --regs "$REGS"
    COMPLETED=$(field "$WORK/fallback-reset.json" completion_watch.completed)
    CODE=$rcode
    local rescued=False
    if [ "$CODE" -eq 0 ] && [ "$COMPLETED" = "True" ]; then rescued=True; fi
    export PRE_START_FALLBACK_RESCUED=$rescued
    if [ "$rescued" != "True" ]; then
      baco_extra
      finish baco-stuck 5
      return 5
    fi
  fi
  # 4. verify
  run_tool after probe
  run_tool post snap --tier2 --regs regs-hawaii.json
  bar_check bar-check-after.json
  read_aer after
  audio_state after
  # The fix dc chose: halt the SMC after the cycle, with the production 0x7c path's own
  # writes, and verify the halted card. The verify reads the halt's state.
  run_tool halt smc-halt
  case $CODE in 3) finish dead-card 4; return 4;; esac
  # 4. verify, on the halted card
  run_tool after probe
  run_tool post snap --tier2 --regs regs-hawaii.json
  bar_check bar-check-after.json
  read_aer after
  audio_state after
  baco_verify 1
  baco_extra
  if [ "$(field "$WORK/verify.json" ok)" != "True" ]; then
    finish baco-verify-failed 5
    return 5
  fi
  # 5. boot
  finish "${BRANCH:-baco}" 0
  return 0
}

passive_start() {   # passive: read the card, log, and let the boot proceed; no writes
  run_tool before probe
  case $CODE in 3) finish dead-card 4; return 4;; esac
  finish passive 0
  return 0
}

if [ "$RESET_MODE" = passive ]; then
  passive_start
  exit $?
fi
if [ "$RESET_MODE" = baco ] || [ "$RESET_MODE" = baco-halt ]; then
  baco_start
  exit $?
fi
bar_check bar-check.json

# The reading that decides everything. A dead path is refused rather than retried.
run_tool before probe
case $CODE in
  0) ;;
  3|1) finish dead-card 4; exit 4;;
  *) finish "probe-failed-$CODE" 5; exit 5;;
esac
case "$(field "$REPORT" config_id_after)" in
  ffff:ffff|ffff*) finish dead-card 4; exit 4;;
esac
[ "$(field "$REPORT" mmio_live)" = "True" ] || { finish dead-card 4; exit 4; }
[ "$(field "$REPORT" smc_dead_index)" != "True" ] || { finish dead-card 4; exit 4; }

# amdgpu's own CIK+ posted test (amdgpu_device_need_post: BIOS_SCRATCH_7 bit 0x200,
# ATOM_S7_ASIC_INIT_COMPLETE_MASK; the driver's scratch arm runs for Bonaire and later and
# the CONFIG_MEMSIZE check is the pre-Bonaire fallback). Bit set reads posted, so the step's
# POSTED is the witness the kernel driver actually uses on this family. The old memsize
# reading stays beside it: `posted` keeps its old meaning in every report and old log, the
# disagreement between the two predicates shows as POSTED differing from it, and
# `posted_agrees` is untouched. A dead path never reaches here: the branches above refuse it.
POSTED=$(field "$REPORT" asic_init_complete)
CLOCK=$(field "$REPORT" smc_clock_on)
FIRMWARE=$(field "$REPORT" smc_firmware)

# A card the step cannot prepare stops the campaign here, and the refusal has to name the one
# recovery the protocol keeps. No branch of this step suspends the host: the machine is shared, and
# the suspend was retired on 2026-12-06 after one of them ended a session instead of the card's
# problem. The remedy is power removed long enough for standby to drain, which is the ladder's last
# rung, the one the record calls "always worked".
refuse() {   # refuse <branch> <what was read>
  printf 'the pre-start step cannot prepare this card: %s\n' "$2" >&2
  printf 'recover with a cold boot, PSU off for 30 s so standby power drains, then re-run\n' >&2
  finish "$1" 5
  exit 5
}

if [ "$BOOT_ONLY" = 1 ]; then
  if [ "$CLOCK" != "True" ]; then
    # A boot does not restart a halted SMC; the first ladder run learned that the expensive way.
    smc_image_check
    [ "$IMAGE_OK" = "yes" ] || { finish image-invalid 5; exit 5; }
    run_tool release smc-start
    [ "$CODE" -eq 0 ] || { finish release-failed 5; exit 5; }
    run_tool released probe
    [ "$CODE" -eq 0 ] || { finish release-probe-failed 5; exit 5; }
  fi
  finish boot 0
  exit 0
fi

# An unposted card boots directly (call/0038): the post-S3 boots and every cold first boot in the record
# passed without a host write, and W2b showed the suspend is what did not post the card, the boot was.
if [ "$POSTED" != "True" ]; then finish boot 0; exit 0; fi
if [ "$CLOCK" = "True" ] && [ "$FIRMWARE" != "True" ]; then
  refuse rom-no-firmware "the SMC sits in the boot ROM and carries no image to restart (X1)"
fi

BRANCH=reset
if [ "$CLOCK" != "True" ]; then
  smc_image_check
  [ "$IMAGE_OK" = "yes" ] || { finish image-invalid 5; exit 5; }
  run_tool smc-start smc-start
  if [ "$CODE" -ne 0 ]; then refuse smc-start-failed "smc-start exited $CODE"; fi
  run_tool check probe
  if [ "$(field "$REPORT" smc_firmware)" != "True" ]; then
    refuse smc-start-no-firmware "smc-start ran and the SMC did not reach firmware"
  fi
  BRANCH=release-reset
fi

# The completion witness (call/0039, brief v4): mark the GFX sentinels, act, watch the witnesses until the
# hold policy says stop, then unmark before anything can boot. The unmark runs whatever the write did,
# because a mark left behind would be read as a clearing by the next row.
attempt() {   # attempt <suffix> <extra tool args...>: one mark / write / unmark cycle
  local suffix=$1; shift
  # --tier2 reads the wide register set as well as the sentinels, so the row's depth covers SDMA, MC, IH and
  # display and not only the GFX domain the sentinels live in.
  run_tool "mark$suffix" snap --mark --tier2 --regs "$REGS"
  if [ "$RUNG" = 1 ]; then
    run_tool "reset$suffix" reset --scope gfx --regs "$REGS" --rung-watch --hold "$HOLD" --pattern-test "$@"
  elif [ "$WATCH" = 1 ]; then
    run_tool "reset$suffix" reset --scope gfx --regs "$REGS" --completion-watch --hold "$HOLD" "$@"
  else
    run_tool "reset$suffix" reset --scope gfx --regs "$REGS" --complete "$SENTINEL" --complete-ms "$COMPLETE_MS" "$@"
  fi
  local rcode=$CODE
  if [ -n "$SNAP_DIR" ]; then
    # The depth pair, taken outside the window: the marked snap from before the write and a clean one after it,
    # before the unmark puts the sentinels back. The row diffs these against a fresh baseline.
    mkdir -p "$SNAP_DIR"
    cp "$WORK/mark$suffix.json" "$SNAP_DIR/$BRANCH-dirty$suffix.json" 2>/dev/null
    # run_tool appends its own --out, so the hand-off calls the tool directly and records the action itself.
    local scode=0
    "${TOOL[@]}" snap --tier2 --regs "$REGS" "${ARGS[@]}" --label "pre-start-snap$suffix" \
      --out "$SNAP_DIR/$BRANCH-after$suffix.json" >/dev/null 2>&1 || scode=$?
    printf 'snap --tier2 -> %s\t%s\n' "$SNAP_DIR/$BRANCH-after$suffix.json" "$scode" >> "$ACTIONS"
  fi
  run_tool "unmark$suffix" unmark --pre "$WORK/mark$suffix.json" --regs "$REGS"
  COMPLETED=$(field "$WORK/reset$suffix.json" completion_watch.completed)
  CODE=$rcode
}

attempt ""
case $CODE in
  0) ;;
  2) refuse write-refused "the reset tool refused the write at this scope (exit 2)";;
  3) finish dead-card 4; exit 4;;
  *) finish "reset-failed-$CODE" 5; exit 5;;
esac

# Brief v4's decision rule. With the watch on, an unfinished reset is not booted on: one retry, and
# then a refusal. With it off, nothing is known about completion and the older behaviour stands,
# because refusing on an unmeasured value would be a claim dressed as a guard.
if [ "$WATCH" = 1 ] && [ "$COMPLETED" != "True" ]; then
  if [ "$CLOCK" = "True" ]; then
    run_tool release2 smc-start
  fi
  attempt "-retry"
  case $CODE in
    0) ;;
    3) finish dead-card 4; exit 4;;
    *) finish "reset-failed-$CODE" 5; exit 5;;
  esac
  if [ "$COMPLETED" != "True" ]; then
    # Named for what was read: the witnesses say the reset did not finish, which is a different fact
    # from a dead card, and both stop the boot.
    refuse reset-incomplete "the completion witnesses say the reset did not finish after one retry"
  fi
  BRANCH="$BRANCH-retry"
fi

run_tool after probe
finish "$BRANCH" 0
exit 0
