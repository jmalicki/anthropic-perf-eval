"""Cases for tests/test_priced_chain.py, run there in a child pytest.

The modules under test import the pip OR-Tools package, which cannot share a process with
scheduler_rs (tests/test_no_toplevel_ortools.py). The full-size check (the 881 tape to 880 with no
hand-picked arguments) is tests/test_880_pin.py::test_priced_chain_without_hand_arguments (deep).
"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.research import header_vector_materialization as H
from scripts.research import inverse_affine_flow as I
from scripts.research import priced_chain
from scripts.research.affine_select_repack import read_json

ROOT = Path(__file__).resolve().parents[1]


def op(cycle, engine):
    return SimpleNamespace(cycle=cycle, engine=engine)


# Three replaceable issues: two FLOW issues at tick 9 that one recipe covers, and one ALU issue at
# tick 15 that another recipe covers. There is one bank, so only one recipe can be chosen.
OPS = [op(15, "alu"), op(9, "flow"), op(9, "flow")]
OFFERS = [
    H.Offer(100, ("+", 100, 0, 0), {1: 0, 2: 1}),
    H.Offer(100, ("-", 100, 0, 0), {0: 0}),
]
BANKS = [(800, 100)]


def chosen(required=()):
    selected, report = H.choose(OFFERS, OPS, (), 1.0, BANKS, required)
    return sorted(i for offer in selected for i in offer.lanes), report["status"]


def test_covers_retire_the_most_issues_by_default():
    assert chosen() == ([1, 2], "OPTIMAL")


def test_a_required_row_steers_the_covers():
    assert chosen(required=(("alu", 15, 1),)) == ([0], "OPTIMAL")


def test_an_unmeetable_required_row_is_infeasible():
    assert chosen(required=(("alu", 15, 2),))[1] == "INFEASIBLE"
    assert chosen(required=(("load", 3, 1),))[1] == "INFEASIBLE"


def test_materialize_rejects_malformed_required_rows():
    for row in (("gpu", 1, 1), ("alu", -1, 1), ("alu", 1, 0)):
        with pytest.raises(ValueError, match="required rows"):
            H.materialize({"instrs": []}, required=(row,))


def test_overflow_lists_fixed_rows_over_capacity_and_ignores_flow():
    ops = [op(15, "alu")] * 13 + [op(15, "flow")] * 3 + [op(2, "load")] * 3 + [op(4, "valu")] * 6
    assert I.overflow(ops) == [(2, "load", 1), (15, "alu", 1)]


def test_packages_keep_discovery_order():
    original = [op(0, "valu"), op(0, "flow"), op(0, "valu")]
    offers = {0: ["a", "b"], 1: ["x"], 2: ["c"]}
    assert list(I.packages(original, offers)) == [
        {0: "a"},
        {1: "x", 0: "a"},
        {0: "b"},
        {1: "x", 0: "b"},
        {2: "c"},
        {1: "x", 2: "c"},
    ]


def test_budgets_and_cut_limit_are_checked(tmp_path):
    for kwargs, message in (
        ({"price_budget": 0.0}, "price deterministic budget"),
        ({"step_budget": float("nan")}, "step deterministic budget"),
        ({"cut_limit": -1}, "cut limit"),
    ):
        with pytest.raises(ValueError, match=message):
            priced_chain.run({"instrs": []}, tmp_path / "out", **kwargs)


def test_a_tape_without_a_certificate_stops_before_rewriting(tmp_path):
    kernel = tmp_path / "kernel.json"
    result = subprocess.run(
        [
            sys.executable,
            "generate_ssa_kernel.py",
            "--use-greedy",
            "--forest-height",
            "3",
            "--batch-size",
            "16",
            "--rounds",
            "2",
            "--execution-contract",
            "graded",
            "--validate",
            "--save-kernel",
            str(kernel),
            "--output-json",
            str(tmp_path / "schedule.json"),
            "-q",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    report = priced_chain.run(read_json(kernel), tmp_path / "chain", price_budget=4.0)
    assert report["status"] == "no_certificate"
    assert report["prices"]["status"] != "capacity_infeasible"
    assert list(report["stages"]) == ["c0"]
    assert json.loads((tmp_path / "chain" / "report.json").read_text())["status"] == "no_certificate"
    assert not (tmp_path / "chain" / "certificate.json").exists()
