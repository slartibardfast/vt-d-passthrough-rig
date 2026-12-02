#!/usr/bin/env bash
# Put a step marker on the disk before the step runs (plan/0011): one line through journald, which
# flushes error-priority lines at once, and one appended to a file with O_SYNC. After a host halt
# the last line names the step that was running.
# Usage: host-mark.sh STEP [detail...]
set -euo pipefail
LOG=${HOST_LOG:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/work/host-log}
mkdir -p "$LOG"
line="$(date -u +%FT%T.%NZ) $$ ${*:-(no step)}"
logger -p err -t gpu-run "$line"
python3 -c 'import os,sys; f=os.open(sys.argv[1], os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_SYNC, 0o644); os.write(f, (sys.argv[2]+"\n").encode()); os.close(f)' "$LOG/steps.log" "$line"
