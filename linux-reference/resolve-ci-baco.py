#!/usr/bin/env python3
"""Resolve ci_baco.c's BACO command tables into numeric JSON.

Reads the tables and local #defines from the kernel's ci_baco.c and every
constant (mm*, ix*, *_MASK, *__SHIFT) from the downloaded asic_reg headers.
No hardware, no execution: a build-time transcript for the rig's baco mode.
"""
import json
import re
import sys

K = "/home/dconnolly/linux-zen-patched/src/linux-7.2.15/drivers/gpu/drm/amd"
SRC = K + "/pm/powerplay/hwmgr/ci_baco.c"
HDRS = [
    K + "/include/asic_reg/bif/bif_4_1_d.h",
    K + "/include/asic_reg/bif/bif_4_1_sh_mask.h",
    K + "/include/asic_reg/dce/dce_8_0_d.h",
    K + "/include/asic_reg/dce/dce_8_0_sh_mask.h",
    K + "/include/asic_reg/gca/gfx_7_2_d.h",
    K + "/include/asic_reg/gca/gfx_7_2_sh_mask.h",
    K + "/include/asic_reg/gmc/gmc_7_1_d.h",
    K + "/include/asic_reg/gmc/gmc_7_1_sh_mask.h",
    K + "/include/asic_reg/smu/smu_7_0_1_d.h",
    K + "/include/asic_reg/smu/smu_7_0_1_sh_mask.h",
]

consts = {}
def add_val(tok):
    if tok in consts or re.match(r'^0[xX][0-9a-fA-F]+$', tok) or re.match(r'^\d+$', tok):
        return
    m = re.search(r'#define\s+%s\s+([0-9a-fA-Fx]+)\s*$' % re.escape(tok),
                  "\n".join(open(h, errors="ignore") for h in HDRS), re.M) if False else None

text = "\n".join(open(h, errors="ignore").read() for h in HDRS)
for m in re.finditer(r'#define\s+(\w+)\s+(0[xX][0-9a-fA-F]+)\s*(?:/\*.*)?$', text, re.M):
    consts.setdefault(m.group(1), int(m.group(2), 16))
# ci_baco.c's own defines (e.g. the PWRGOOD sum) resolved recursively
src = open(SRC).read()
defines = {}
for m in re.finditer(r'#define\s+(\w+)\s+(.+?)\s*(?:/\*.*)?$', src, re.M):
    defines[m.group(1)] = m.group(2).strip()

def val(tok, depth=0):
    if re.match(r'^0[xX][0-9a-fA-F]+$', tok):
        return int(tok, 16)
    if re.match(r'^\d+$', tok):
        return int(tok)
    if tok in consts:
        return consts[tok]
    if tok in defines and depth < 4:
        parts = defines[tok].split("+")
        if all(re.match(r'^[\w]+$', p.strip()) for p in parts) and len(parts) > 1:
            return sum(val(p.strip(), depth + 1) for p in parts)
        return val(defines[tok], depth + 1)
    return None

TABLES = ["gpio_tbl", "enable_fb_req_rej_tbl", "use_bclk_tbl", "turn_off_plls_tbl",
          "enter_baco_tbl", "exit_baco_tbl", "clean_baco_tbl"]
out = {}
bad = []
for t in TABLES:
    body = re.search(r'static const struct baco_cmd_entry %s\[\]\s*=\s*\{(.*?)\n\};' % t,
                     src, re.S)
    if not body:
        bad.append((t, "table not found"))
        continue
    rows = re.findall(r'\{\s*(CMD_\w+)\s*,\s*([^}]+?)\s*\}', body.group(1))
    rows2 = []
    for cmd, fields in rows:
        toks = [x.strip() for x in fields.split(",") if x.strip()]
        if len(toks) != 5:
            bad.append((t, "field count %d: %s" % (len(toks), fields)))
            continue
        mm, mask, shift, timeout, v = toks
        row = {"cmd": cmd,
               "mm": val(mm), "mm_name": mm,
               "mask": val(mask), "mask_name": mask,
               "shift": val(shift), "shift_name": shift,
               "timeout": val(timeout), "timeout_name": timeout,
               "val": val(v), "val_name": v}
        for k in ("mm", "mask", "shift", "timeout", "val"):
            if row[k] is None:
                bad.append((t, "unresolved %s=%s" % (k, row[k + "_name"])))
        rows2.append(row)
    out[t] = rows2

print(json.dumps({"tables": out, "unresolved": bad}, indent=1))
sys.exit(1 if bad else 0)
