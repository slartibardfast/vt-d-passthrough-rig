"""The attribution row's tally and registered Fisher test (plan/0012#the-attribution-row-run)."""
import json
import subprocess
import sys
from pathlib import Path

RIG = Path(__file__).resolve().parent.parent
TOOL = RIG / "attribution-row-summary.py"


def run(evidence, order):
    r = subprocess.run([sys.executable, str(TOOL), "--evidence", str(evidence),
                        "--order", str(order)], capture_output=True, text=True)
    return r, json.loads(r.stdout) if r.stdout.strip() else None


def make(tmp_path, order_rows, judgements):
    ev = tmp_path / "ev"
    ev.mkdir()
    order = tmp_path / "order.tsv"
    order.write_text("row\tarm\tin_arm\n" + "".join("%s\t%s\t%s\n" % r for r in order_rows))
    for row, doc in judgements.items():
        (ev / doc["_name"]).write_text(json.dumps(doc))
    return ev, order


def test_the_registered_fisher_one_sided_value_is_the_reference():
    """Ten hangs in twenty against two in twenty is one-sided p 0.0069 (plan/0012)."""
    sys.path.insert(0, str(RIG))
    import importlib.util
    spec = importlib.util.spec_from_file_location("ars", TOOL)
    ars = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ars)
    p = ars.fisher_one_sided_less(2, 20, 10, 20)
    assert abs(p - 0.0069) < 0.0001


def test_the_tally_uses_the_rerun_for_row_1_and_counts_hangs(tmp_path):
    rows = [(1, "superset", 1), (2, "bare", 1), (3, "superset", 2), (4, "bare", 2)]
    docs = {
        "1": {"_name": "row-1.judged", "outcome": "INVALID"},
        "1b": {"_name": "row-1.rerun.judged", "outcome": "PASS", "flags": []},
        "2": {"_name": "row-2.judged", "outcome": "HANG", "flags": []},
        "3": {"_name": "row-3.judged", "outcome": "HANG", "flags": ["guard-never-armed"]},
        "4": {"_name": "row-4.judged", "outcome": "PASS", "flags": []},
    }
    ev, order = make(tmp_path, rows, docs)
    r, doc = run(ev, order)
    assert r.returncode == 0, r.stderr
    a = doc["arms"]
    assert a["superset"]["valid"] == 2 and a["superset"]["hang"] == 1
    assert a["superset"]["guard_never_armed"] == 1
    assert a["bare"]["valid"] == 2 and a["bare"]["hang"] == 1
    assert doc["fisher"]["superset_vs_bare"]["p_one_sided"] is not None
    assert doc["complete"] is False


def test_all_pass_gives_p_one():
    pass
