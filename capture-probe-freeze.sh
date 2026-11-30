#!/usr/bin/env bash
# Freeze the guest at the GART's enable, read the live table, and judge the boot (plan/0010).
#
# The driver unbinds every GART entry on the probe-failure path, and the unbind writes the dummy page
# with zero flags, so the hold-time table is that fill (measured 2026-11-30). The bindings exist only
# between the GART's enable and the teardown. The console carries information lines only at loglevel
# eight on this kernel, so the launcher is asked for that, and this script watches the serial file for
# the driver's GART line, sends `stop` the moment it appears, reads the whole table while the vCPUs are
# frozen, then `cont`s the guest to its hold.
#
# The evidence carries the frozen sample (the driver's bindings), the hold samples (which judge the
# outcome), the guest's own report lines, the GLKVM observation and this boot's journal lines. Both
# judges run: check-linux-reference.py names working or wedge, check-iommu-faults.py names or declares
# every DMA the host IOMMU rejected.
#
# Usage: capture-probe-freeze.sh [--driver NAME] [--evidence FILE] [--hold SECONDS] [--thp-off]
#                                [-- LAUNCHER FLAGS]
set -uo pipefail
cd "$(dirname "$0")"
DRIVER=amdgpu
EV=work/evidence/iommu-probe-freeze.txt
HOLD=120
THP=0
FLAGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --driver) DRIVER=$2; shift 2;;
    --evidence) EV=$2; shift 2;;
    --hold) HOLD=$2; shift 2;;
    --thp-off) THP=1; shift;;
    --) shift; FLAGS=("$@"); break;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2;;
  esac
done
./guest-running.sh check >/dev/null 2>&1 && { printf 'guest up; refusing\n' >&2; exit 2; }
./kdc-running.sh check >/dev/null 2>&1 && { printf 'collector up; refusing\n' >&2; exit 2; }
mkdir -p "$(dirname "$EV")"
THP_FILE=/sys/kernel/mm/transparent_hugepage/enabled
THP_NOTE_FILE=$(mktemp /tmp/opencode/thp-note.XXXXXX)
thp_active() { sudo cat "$THP_FILE" | tr ' ' '\n' | sed -n 's/^\[\(.*\)\]$/\1/p'; }
thp_note() { printf '%s\n' "$*" >> "$THP_NOTE_FILE"; }
THP_BEFORE=
restore_thp() {
  [ -n "$THP_BEFORE" ] || return 0
  printf '%s\n' "$THP_BEFORE" | sudo tee "$THP_FILE" >/dev/null 2>&1
  thp_note "thp after=$(thp_active) (restore to $THP_BEFORE requested)"
}
trap restore_thp EXIT
if [ "$THP" = 1 ]; then
  THP_BEFORE=$(thp_active)
  printf 'never\n' | sudo tee "$THP_FILE" >/dev/null 2>&1
  THP_DURING=$(thp_active)
  thp_note "thp before=$THP_BEFORE during=$THP_DURING"
  if [ "$THP_DURING" != never ]; then
    printf 'thp: the change did not take (before=%s during=%s); refusing to call this the granularity boot\n' "$THP_BEFORE" "$THP_DURING" >&2
  else
    printf 'thp: before=%s during=never\n' "$THP_BEFORE"
  fi
else
  thp_note "thp unchanged ($(thp_active))"
fi
LOG=$(mktemp /tmp/opencode/probe-freeze.XXXXXX)
GL=/tmp/opencode/glkvm-$(basename "$EV" .txt)
rm -rf /tmp/opencode/chrome-glkvm "$GL.out"
START=$(date '+%Y-%m-%d %H:%M:%S')
./run-linux-reference.sh --driver "$DRIVER" --hold "$HOLD" --verbose-console "${FLAGS[@]}" > "$LOG" 2>&1 &
launcher=$!
sleep 2
RUN=$(grep -oE 'run directory: .*' "$LOG" | cut -d' ' -f3)
[ -n "$RUN" ] || { printf 'no run directory\n' >&2; kill "$launcher" 2>/dev/null; exit 1; }
printf 'run: %s   flags: %s\n' "${RUN##*/}" "${FLAGS[*]:-none}"
python3 read-hw-state.py --out "$RUN/probe-frozen.txt" \
  --freeze-on-log "$RUN/serial.log:PCIE GART.*enabled" \
  --samples 1 --dma --ring --gart --resume > "$RUN/probe-frozen.log" 2>&1
printf 'frozen read exit=%s\n' "$?"
grep -E '^(frozen|resumed|target |gart entries|gart_table)' "$RUN/probe-frozen.log" | head -10
held=0
for _ in $(seq 1 100); do
  grep -aq 'linux-reference: holding' "$RUN/serial.log" 2>/dev/null && { held=1; break; }
  sleep 2
done
printf 'guest holding: %s\n' "$held"
python3 read-hw-state.py --out "$RUN/hold.txt" --samples 2 --interval 5 --dma > /dev/null 2>&1
sudo xxd -p -c 32 /sys/bus/pci/devices/0000:02:00.0/config 2>/dev/null | head -8 | sed 's/^/hostcfg /' > "$RUN/hostcfg.txt"
grep -E '^qemu-(binary|sha256) ' "$LOG" > "$RUN/qemu-binary.txt" 2>/dev/null
grep -hE 'reset_rung|smc_probe|reset_action|reset_caps' "$RUN"/trace*.log 2>/dev/null | sed 's/^/trace /' > "$RUN/trace-keep.txt"
if [ "$held" = 1 ]; then
  chromium --headless=new --remote-debugging-port=9222 --user-data-dir=/tmp/opencode/chrome-glkvm \
    --no-sandbox --disable-gpu --ignore-certificate-errors --autoplay-policy=no-user-gesture-required \
    about:blank > /tmp/opencode/chromium-glkvm.log 2>&1 &
  sleep 4
  GLKVM_PASS=password timeout 120 python3 glkvm-eyes.py "$GL.png" 10 > "$GL.out" 2>&1
  printf 'glkvm-eyes exit=%s\n' "$?"
  ps -C chromium -o pid= 2>/dev/null | xargs -r kill 2>/dev/null
fi
wait "$launcher"
printf 'launcher exit=%s\n' "$?"
restore_thp
trap - EXIT
END=$(date '+%Y-%m-%d %H:%M:%S')
/usr/bin/python3 - "$RUN" "$EV" "$GL.out" "$START" "$END" "$(cat "$THP_NOTE_FILE")" <<'PY'
import json, os, re, subprocess, sys
run, ev, gl, start, end, thp = sys.argv[1:7]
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
with open(ev, 'w') as f:
    f.write('run %s\nwindow %s | %s\n%s\n' % (os.path.basename(run), start, end, thp))
    f.write('sample frozen %s\n' % os.path.join(run, 'probe-frozen.txt'))
    f.write('sample hold %s\n' % os.path.join(run, 'hold.txt'))
    try:
        f.write(open(os.path.join(run, 'qemu-binary.txt'), encoding='utf-8',
                      errors='replace').read())
    except OSError:
        f.write('qemu-binary unknown\n')
    f.write(open(os.path.join(run, 'hold.txt'), encoding='utf-8', errors='replace').read())
    for l in rep.splitlines():
        if l.startswith('/sys/class/drm/card') and 'status=' in l:
            f.write('guest %s\n' % l)
        elif re.search(r'(ring \d+ test failed|ib ring test failed|ring test failed|gfx ring test failed|ring gfx test failed|ring gfx timeout|GPU reset|Fatal error|Initialized (radeon|amdgpu)|GPU not posted|ATOM BIOS)', l):
            f.write('guest dmesg %s\n' % l)
        elif l.startswith('guestcfg '):
            f.write(l + '\n')
    f.write('glkvm %s\n' % (kvm or 'no observation'))
    try:
        for l in open(os.path.join(run, 'hostcfg.txt'), encoding='utf-8', errors='replace'):
            f.write(l if l.startswith('hostcfg ') else 'hostcfg ' + l)
    except OSError:
        pass
    for name, prefix in (('qemu-binary.txt', ''), ('trace-keep.txt', '')):
        try:
            for l in open(os.path.join(run, name), encoding='utf-8', errors='replace'):
                if l.strip():
                    f.write(l if l.endswith('\n') else l + '\n')
        except OSError:
            pass
    for l in dev:
        f.write('journal %s\n' % l)
print('report bytes: %d | journal lines: %d | DMAR faults: %d | glkvm: %s' % (
    len(rep), len(dev), sum('DMAR' in l for l in dev), kvm[:120] or 'no observation'))
PY
./check-linux-reference.py "$EV" --expect any; ref=$?
./check-iommu-faults.py "$EV"; iommu=$?
[ "$ref" = 0 ] && [ "$iommu" = 0 ]
