"""run-linux-reference.sh restores THP on exit: each branch's EXIT trap writes the saved value.

The sudo branch's restore used to put printf escapes inside a single-quoted trap string,
where the shell strips them before printf runs, so the command wrote x27alwaysnx27 into the
sysfs file and every launch left THP at never until the next reboot (measured 2026-12-03).
Each test runs the launcher's own trap line against a file, with sudo standing aside."""
import re
import subprocess
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
LAUNCHER = RIG / "run-linux-reference.sh"


def trap_body(branch_marker):
    """The single-quoted body of the first EXIT trap set after branch_marker."""
    text = LAUNCHER.read_text()
    match = re.compile(r"trap '([^']+)' EXIT").search(text, text.index(branch_marker))
    assert match, "no EXIT trap after: " + branch_marker
    return match.group(1)


def run_trap(body, saved, target):
    script = 'sudo() { "$@"; }; THP_SAVED=%s; THP=%s; %s' % (saved, target, body)
    subprocess.run(["bash", "-c", script], check=True)


def test_the_sudo_branch_restore_writes_the_saved_value(tmp_path):
    target = tmp_path / "enabled"
    target.write_text("never\n")
    run_trap(trap_body("set=never (sudo)"), "always", target)
    assert target.read_text() == "always\n"


def test_the_plain_branch_restore_writes_the_saved_value(tmp_path):
    target = tmp_path / "enabled"
    target.write_text("never\n")
    run_trap(trap_body("set=never\\n"), "madvise", target)
    assert target.read_text() == "madvise\n"
