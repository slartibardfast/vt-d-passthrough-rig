#!/usr/bin/env bash
# Boot the Linux reference with any launcher flags, read the card at the hold, and judge the evidence
# (plan/0010).
#
# Every boot of the Hawaii separation is one delta, and every one is captured the same way: the
# launcher's flags are passed through untouched, the card is read twice at the hold, the guest's
# whole dmesg section and its connector lines, the GLKVM observation, the launcher's exit code
# and this boot's journal lines for the device are appended, and check-linux-reference.py names
# the outcome. The capture is lossless: the filter lives in the judge. The journal window opens
# before QEMU starts and closes after it exits, so the IOMMU faults counted are this boot's alone.
#
# Usage: capture-reference-boot.sh --evidence FILE [--driver NAME] [--hold SECONDS] [--expect OUTCOME]
#                                  [-- LAUNCHER FLAGS]
set -uo pipefail
cd "$(dirname "$0")"
EV=
HOLD=150
DRIVER=amdgpu
EXPECT=any
FLAGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --evidence) EV=$2; shift 2;;
    --driver) DRIVER=$2; shift 2;;
    --hold) HOLD=$2; shift 2;;
    --expect) EXPECT=$2; shift 2;;
    --) shift; FLAGS=("$@"); break;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2;;
  esac
done
[ -n "$EV" ] || { printf 'usage: capture-reference-boot.sh --evidence FILE [--driver NAME] [--hold SECONDS] [--expect OUTCOME] [-- LAUNCHER FLAGS]\n' >&2; exit 2; }
./guest-running.sh check >/dev/null 2>&1 && { printf 'guest up; refusing\n' >&2; exit 2; }
./kdc-running.sh check >/dev/null 2>&1 && { printf 'collector up; refusing\n' >&2; exit 2; }
mkdir -p "$(dirname "$EV")"
LOG=$(mktemp /tmp/opencode/reference-launch.XXXXXX)
GL=/tmp/opencode/glkvm-$(basename "$EV" .txt)
rm -rf /tmp/opencode/chrome-glkvm "$GL.out"
./host-mark.sh launching "driver=$DRIVER ${FLAGS[*]:-no flags}"
START=$(date '+%Y-%m-%d %H:%M:%S')
# setsid puts the launcher in a process group of its own, so the failure path below can stop the
# whole tree. `kill $launcher` reaches only the launcher shell and leaves a child that has already
# begun writing to the card running on, which is the one outcome a pre-flight step must not have.
# The step appends one line per launch, so counting the log now names the line this boot will write. That
# line is the reset-path witness when the boot ran the pre-start step (call/0037), and the judge gets its
# position rather than a guess about which row it belongs to.
STEPLOG=work/evidence/pre-start-reset.jsonl
STEP_BEFORE=$(wc -l < "$STEPLOG" 2>/dev/null || echo 0)
setsid ./run-linux-reference.sh --driver "$DRIVER" --hold "$HOLD" "${FLAGS[@]}" > "$LOG" 2>&1 &
launcher=$!
# The launcher prints its run directory once its guards pass, and the pre-start step can sit in front
# of that line for seconds when the card needs the release. A fixed three-second wait reads that as a
# failed launch and kills a boot that was proceeding, so the line is waited for, up to a bound, and
# the wait stops the moment the launcher is gone because a refusal is not something to wait on. The
# launcher's own output is printed on the way out: a failure that says only "no run directory" costs
# a whole row to diagnose.
RUN=
for _ in $(seq 1 120); do
  RUN=$(grep -oE 'run directory: .*' "$LOG" | cut -d' ' -f3)
  [ -n "$RUN" ] && break
  kill -0 "$launcher" 2>/dev/null || break
  sleep 1
done
if [ -z "$RUN" ]; then
  wait "$launcher" 2>/dev/null
  printf 'no run directory; the launcher exited %s with:\n' "$?" >&2
  cat "$LOG" >&2
  kill -- -"$launcher" 2>/dev/null || kill "$launcher" 2>/dev/null
  exit 1
fi
printf 'run: %s   flags: %s\n' "${RUN##*/}" "${FLAGS[*]:-none}"
held=0
for _ in $(seq 1 100); do
  grep -aq 'linux-reference: holding' "$RUN/serial.log" 2>/dev/null && { held=1; break; }
  sleep 2
done
printf 'guest holding: %s\n' "$held"
[ "$held" = 1 ] && ./host-mark.sh guest-held "$RUN"
if [ "$held" = 1 ]; then
  python3 read-hw-state.py --out "$EV" --samples 2 --interval 5 --dma > /dev/null
  chromium --headless=new --remote-debugging-port=9222 --user-data-dir=/tmp/opencode/chrome-glkvm \
    --no-sandbox --disable-gpu --ignore-certificate-errors --autoplay-policy=no-user-gesture-required \
    about:blank > /tmp/opencode/chromium-glkvm.log 2>&1 &
  # A fixed sleep raced the DevTools port: on 2026-12-04 17:49Z chromium opened it after the
  # 4 s wait, so the eyes got Connection refused and the capture lost the observation. Wait
  # for the endpoint to answer instead, up to 30 s.
  for _ in $(seq 1 30); do
    python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9222/json/version', timeout=2).read()" >/dev/null 2>&1 && break
    sleep 1
  done
  GLKVM_PASS=password timeout 120 python3 glkvm-eyes.py "$GL.png" 10 > "$GL.out" 2>&1
  printf 'glkvm-eyes exit=%s\n' "$?"
  ps -C chromium -o pid= 2>/dev/null | xargs -r kill 2>/dev/null
fi
wait "$launcher"
XC=$?
printf 'launcher exit=%s\n' "$XC"
# The H-skip instrument: the SMC SRAM after the guest, pass or fail, read-only, against the
# firmware the amdgpu guest's driver uploads.
if [ -n "${RUN:-}" ] && [ -f work/linux-reference/hawaii_smc.bin ]; then
  sudo -n python3 -I hawaii_cfg_reset.py smc-sram --smc-addr 0x20000 --smc-bytes 0x20000 \
    --smc-compare work/linux-reference/hawaii_smc.bin \
    --smc-raw "$RUN/smc-after.bin" --out "$RUN/smc-after.json" > "$RUN/smc-after.stdout.json" 2> "$RUN/smc-after.err" \
    || printf 'smc-after: the read did not complete; see smc-after.err\n' >&2
fi
./host-mark.sh qemu-exited "$RUN"
END=$(date '+%Y-%m-%d %H:%M:%S')
/usr/bin/python3 - "$RUN" "$EV" "$GL.out" "$START" "$END" "$XC" <<'PY'
import json, os, re, subprocess, sys
run, ev, gl, start, end, code = sys.argv[1:7]
rep = ''
p = os.path.join(run, 'report.txt')
if os.path.exists(p):
    rep = open(p, 'rb').read().decode('utf-8', 'replace')
kvm = ''
try:
    for line in open(gl):
        if line.startswith('{"ready"'):
            d = json.loads(line)
            t = re.sub(r'\s+', ' ', d.get('text', ''))
            i = t.find('WebRTC')
            kvm = t[i:i + 110] if i >= 0 else t[:200]
            v = d.get('video', {})
            kvm += ' | video %sx%s readyState %s' % (v.get('w'), v.get('h'), v.get('readyState'))
except OSError:
    pass
journal = subprocess.run(['journalctl', '-k', '--no-pager', '--since', start, '--until', end],
                         capture_output=True, text=True).stdout
dev = [l for l in journal.splitlines() if re.search(r'02:00\.[01]', l) and re.search(r'DMAR|resetting|reset done', l)]
with open(ev, 'a') as f:
    f.write('run %s\n' % os.path.basename(run))
    for l in dev:
        f.write('journal %s\n' % l)
    # The report is sectioned (=== name ===). The dmesg section lands whole, so a later judge
    # can read a line nobody filtered for; the connector lines and the guest's PCI list are kept
    # as before.
    section = None
    for l in rep.splitlines():
        m = re.match(r'^=== (.*) ===$', l)
        if m:
            section = m.group(1)
        elif section == 'dmesg':
            f.write('guest dmesg %s\n' % l)
        elif l.startswith('/sys/class/drm/card') and 'status=' in l:
            f.write('guest %s\n' % l)
        elif re.match(r'^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7] ', l):
            # The guest's PCI list: each device with its sysfs path, the topology as the guest sees it
            # (plan/0011).
            f.write('guest pci %s\n' % l)
    f.write('exit %s\n' % code)
    f.write('glkvm %s\n' % (kvm or 'no observation'))
print('report bytes: %d | journal lines: %d | DMAR faults: %d | glkvm: %s' % (
    len(rep), len(dev), sum('DMAR' in l for l in dev), kvm[:120] or 'no observation'))
PY
# The boot's own binary digest belongs in the evidence: a stage without the binary that produced it
# cannot be compared with another boot (plan/0011). The launcher writes the pair into the run.
cat "$RUN/qemu-binary.txt" >> "$EV"
# The reset trace of the same run belongs in the evidence: a working verdict needs the reset-path
# trace, and the SMC probe names the card's state when the quirk ran.
grep -hE 'reset_rung|reset_caps|smc_probe|smc_load|smc_start|smc_left|reset_action|reset_proof|reset_recovered|reset_write|reset_timeout|reset_skipped|reset_regs' "$RUN"/trace*.log 2>/dev/null | sed 's/^/trace /' >> "$EV"
# The evidence reaches the disk before the judge runs: the host has halted within a minute of a
# guest's exit, and an unsynced transcript would be lost (plan/0011).
sync
./host-mark.sh evidence-on-disk "$(basename "$EV")"
JUDGE=()
case " ${FLAGS[*]-} " in
  *" --pre-start-reset "*) JUDGE=(--step-log "$STEPLOG" --step-line $((STEP_BEFORE + 1)));;
esac
./check-linux-reference.py "$EV" --expect "$EXPECT" ${JUDGE[@]+"${JUDGE[@]}"}
