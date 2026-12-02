#!/usr/bin/env python3
"""Append one row of the host's voltages, fans and temperatures per second, synced to the disk.

The host halted twice with nothing logged (plan/0011). A power or thermal event shows here as the
last row before a gap. Usage: log-host-sensors.py [FILE] [--interval SECONDS]
"""
import os
import subprocess
import sys
import time

args = [a for a in sys.argv[1:] if not a.startswith("--")]
path = args[0] if args else "sensors.log"
interval = float(sys.argv[sys.argv.index("--interval") + 1]) if "--interval" in sys.argv else 1.0
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_SYNC, 0o644)
while True:
    out = subprocess.run(["sensors"], capture_output=True, text=True).stdout
    row = " ".join(l.strip() for l in out.splitlines() if l.strip() and not l.startswith(("/", "  ")) and ":" in l)
    os.write(fd, ("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), row)).encode())
    time.sleep(interval)
