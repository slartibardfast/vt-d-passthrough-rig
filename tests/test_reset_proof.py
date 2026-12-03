"""check-reset-proof.py on a synthetic session: the fingerprint proof's pass and fail paths.

The real session's evidence lives under ignored work/ paths; the test builds the same
shape in a temp tree and exercises the checker's rules, not the hardware (plan/0011).
"""
import json
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "check-reset-proof.py"

BOOT_OK = ("linux-reference: report written to /dev/vda (264909 bytes)\n"
           "/sys/class/drm/card0-HDMI-A-1 status=connected enabled=enabled\n"
           "launcher exit: 0\n")
BOOT_FAIL = ("linux-reference: report written to /dev/vda (327211 bytes)\n"
             "launcher exit: 0\n")
JOURNAL_OK = "vfio-pci 0000:02:00.0: enabling device\n"


def write_trial(root, name, reset=None, diff=None, boot=BOOT_OK, journal=JOURNAL_OK,
                pre_cfg=None, post_cfg=None, sums=True):
    td = root / name
    td.mkdir(parents=True)
    if reset is not None:
        (td / "reset.json").write_text(json.dumps(reset))
    if diff is not None:
        (td / "diff.json").write_text(json.dumps(diff))
        (td / "pre.json").write_text(json.dumps({"config_hex": pre_cfg or CFG_BASE.hex()}))
        (td / "post.json").write_text(json.dumps({"config_hex": post_cfg or CFG_BASE.hex()}))
    (td / "boot.launcher.txt").write_text(boot)
    (td / "boot.journal.txt").write_text(journal)
    if sums:
        import hashlib
        lines = []
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.name != "SHA256SUMS":
                lines.append("%s  %s" % (hashlib.sha256(p.read_bytes()).hexdigest(),
                                         p.relative_to(root)))
        (root / "SHA256SUMS").write_text("\n".join(lines) + "\n")


RESET_OK = {"verdict": {"magic_accepted_by_raw_path": True}}
DIFF_OK = {"domains": {"bif": "untouched", "bios_scratch": "untouched", "smc": "untouched",
                       "gfx": "cleared", "srbm": "no-evidence", "sdma": "cleared",
                       "mc": "cleared", "ih": "cleared", "display": "cleared"},
           "config_bytes_changed": ["0x7c"]}

CFG_BASE = bytearray(256)
CFG_BASE[0:4] = (0x67B0 | (0x1002 << 16)).to_bytes(4, "little")
CFG_BASE[0x58:0x5C] = (0x0012A010).to_bytes(4, "little")
CFG_BASE[0x7C:0x80] = (0x00700000).to_bytes(4, "little")
CFG_BASE[0x06] = 0x18                      # Cap+ and the Interrupt Status bit pending
MAGIC = 0x39D5E86B


def config_hex(**edits):
    cfg = bytearray(CFG_BASE)
    for off, val in edits.items():
        cfg[int(off, 16)] = val
    return bytes(cfg).hex()


def run(root):
    proc = subprocess.run([sys.executable, str(TOOL), str(root)],
                          capture_output=True, text=True)
    return proc.returncode, proc.stdout


def test_a_proving_session_passes(tmp_path):
    write_trial(tmp_path, "qemu-sequence", RESET_OK, DIFF_OK)
    write_trial(tmp_path, "replication-1", RESET_OK, DIFF_OK)
    code, out = run(tmp_path)
    assert code == 0
    assert "sha256sum -c: all verify" in out
    assert "ok: the config reset reached the card in 2 of 2 config-reset trials" in out


def test_a_reset_that_reaches_a_forbidden_domain_fails(tmp_path):
    diff = dict(DIFF_OK, domains={**DIFF_OK["domains"], "bif": "cleared"})
    write_trial(tmp_path, "trial", RESET_OK, diff)
    code, out = run(tmp_path)
    assert code == 1 and "FAIL bif is cleared" in out


def test_no_cleared_domain_fails(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK,
                {k: "untouched" for k in ("bif", "bios_scratch", "smc", "gfx", "sdma",
                                          "mc", "ih", "display")})
    code, out = run(tmp_path)
    assert code == 1 and "FAIL no reset domain cleared" in out


def test_config_bytes_outside_the_rule_fail(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK, DIFF_OK,
                post_cfg=config_hex(**{"0x7c": 0x6B, "0x40": 0xFF}))
    code, out = run(tmp_path)
    assert code == 1 and "0x40" in out


def test_the_magic_dword_and_the_status_bit_are_explained(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK, DIFF_OK,
                post_cfg=config_hex(**{"0x7c": 0x6B, "0x06": 0x10}))
    code, out = run(tmp_path)
    assert code == 0 and "ok: the config reset reached the card in 1 of 1 config-reset trials" in out


def test_a_status_bit_other_than_interrupt_status_fails(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK, DIFF_OK,
                post_cfg=config_hex(**{"0x06": 0x14}))
    code, out = run(tmp_path)
    assert code == 1 and "0x6" in out


def test_a_failing_boot_fails_the_trial(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK, DIFF_OK, boot=BOOT_FAIL)
    code, out = run(tmp_path)
    assert code == 1 and "FAIL the boot after the trial shows no connector enabled" in out


def test_a_journal_fault_fails_the_trial(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK, DIFF_OK,
                journal=JOURNAL_OK + "DMAR: DRHD: fault 0x0c\n")
    code, out = run(tmp_path)
    assert code == 1 and "FAIL the boot's journal carries a DMAR fault" in out


def test_a_skipped_trial_is_named_not_judged(tmp_path):
    write_trial(tmp_path, "skipped-trial",
                dict(RESET_OK, skipped="SMC not running"), DIFF_OK)
    code, out = run(tmp_path)
    assert code == 1 and "FAIL every trial was skipped" in out
    assert "skipped: SMC not running" in out


def test_a_softreset_trial_is_named_not_judged(tmp_path):
    write_trial(tmp_path, "softreset-fair", dict(RESET_OK, mode="softreset"), DIFF_OK)
    write_trial(tmp_path, "qemu-sequence", RESET_OK, DIFF_OK)
    code, out = run(tmp_path)
    assert code == 0 and "not a config-reset trial (mode softreset), not judged" in out
    assert "ok: the config reset reached the card in 1 of 2 config-reset trials" in out


def test_edited_evidence_fails_the_sums(tmp_path):
    write_trial(tmp_path, "trial", RESET_OK, DIFF_OK)
    (tmp_path / "trial" / "diff.json").write_text(json.dumps(DIFF_OK))  # same bytes, rewrite mtime-free
    # now edit a file without refreshing SHA256SUMS
    (tmp_path / "trial" / "boot.journal.txt").write_text(JOURNAL_OK + "extra\n")
    code, out = run(tmp_path)
    assert code == 1 and "FAIL the session's SHA256SUMS do not verify" in out


def test_a_session_without_trials_fails(tmp_path):
    (tmp_path / "empty").mkdir()
    code, out = run(tmp_path)
    assert code == 1 and "FAIL no reset trial in the session directory" in out
