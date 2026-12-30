"""The superset ledger's verifier (plan/0012#the-outstanding-items-ledger)."""
import os
import shutil
import subprocess
import sys
import tempfile

RIG = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LEDGER = os.path.join(RIG, "fixtures", "superset", "ledger.tsv")
TOOL = os.path.join(RIG, "superset-ledger.py")


def run(*args):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True)


def test_shipped_ledger_verifies():
    r = run("--verify")
    assert r.returncode == 0, r.stderr
    assert "every row names a closing plan/0012 task" in r.stdout


def test_row_without_closer_fails():
    with tempfile.TemporaryDirectory() as d:
        bad = os.path.join(d, "ledger.tsv")
        shutil.copy(LEDGER, bad)
        with open(bad, "a") as f:
            f.write("x-new-thing\tinstrument\tsome item without a task\topen\t\tnote\n")
        r = run("--verify", "--ledger", bad)
        assert r.returncode != 0
        assert "not a plan/0012 task anchor" in r.stderr


def test_anchor_not_in_plan_fails():
    with tempfile.TemporaryDirectory() as d:
        bad = os.path.join(d, "ledger.tsv")
        shutil.copy(LEDGER, bad)
        with open(bad, "a") as f:
            f.write("x-phantom-task\tinstrument\trow naming a task that does not exist\topen\t"
                    "plan/0012#the-task-that-never-was\tnote\n")
        plan = os.path.join(d, "plan.md")
        with open(LEDGER) as f:
            head = f.readline()
        with open(plan, "w") as f:
            f.write(head)
            f.write("### A real task {#a-real-task}\n")
            for line in open(LEDGER).readlines()[1:]:
                f.write(line.replace("#the-", "#a-real-task-nope-#the-", 0) if False else line)
        r = run("--verify", "--ledger", bad, "--plan", plan)
        assert r.returncode != 0
        assert "anchor plan/0012#" in r.stderr and "not found in the plan" in r.stderr


def test_duplicate_id_fails():
    with tempfile.TemporaryDirectory() as d:
        bad = os.path.join(d, "ledger.tsv")
        lines = open(LEDGER).readlines()
        with open(bad, "w") as f:
            f.writelines(lines)
            f.write(lines[1])
        r = run("--verify", "--ledger", bad)
        assert r.returncode != 0
        assert "duplicate id" in r.stderr


def with_receipts(tmp_path, state, disposition):
    ledger = tmp_path / "ledger.tsv"
    ledger.write_text(open(LEDGER).readline() + "x-row\tinstrument\tan item\t%s\tplan/0012#a-task\ta note\n" % state)
    receipts = tmp_path / "receipts"
    receipts.write_text('[receipt "plan/0012#other"]\n    disposition = done\n' + (
        '\n[receipt "plan/0012#a-task"]\n    disposition = %s\n' % disposition if disposition else ""))
    return run("--verify", "--ledger", str(ledger), "--receipts", str(receipts))


def test_a_finished_closer_does_not_leave_its_row_open(tmp_path):
    """On 2026-12-30 thirty rows still read absent or open after their closing tasks were done."""
    for state in ("absent", "partial", "open"):
        for disposition in ("done", "skip"):
            r = with_receipts(tmp_path, state, disposition)
            assert r.returncode != 0 and "stale" in r.stderr, (state, disposition)
        assert with_receipts(tmp_path, state, None).returncode == 0
    assert with_receipts(tmp_path, "closed", "done").returncode == 0


def test_a_row_is_not_closed_before_its_closer(tmp_path):
    for state in ("closed", "waived"):
        r = with_receipts(tmp_path, state, None)
        assert r.returncode != 0 and "no receipt" in r.stderr, state
