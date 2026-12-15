"""Cases for tests/test_priced_chain.py, run there in a child pytest.

The modules under test import the pip OR-Tools package, which cannot share a process with
scheduler_rs (tests/test_no_toplevel_ortools.py). The full-size check (the 881 tape to 880 with no
hand-picked arguments) is tests/test_880_pin.py::test_priced_chain_without_hand_arguments (deep).
"""

import hashlib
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
            "--memory-contract",
            "frame-preserving",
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
    cli = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.priced_chain",
            str(kernel),
            "--out-dir",
            str(tmp_path / "cli"),
            "--price-deterministic-time",
            "4",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert cli.returncode == 1, cli.stdout[-2000:] + cli.stderr[-2000:]
    saved = json.loads((tmp_path / "cli" / "report.json").read_text())
    assert saved["status"] == "no_certificate"
    assert saved["input_sha256"] == hashlib.sha256(kernel.read_bytes()).hexdigest()
    assert saved["prices"]["deterministic_budget"] == 4
    assert saved["prices"]["lp_iterations"] >= 0
    assert saved["ortools_version"] and saved["cp_sat"]["workers"] == 1


# The cut: the covers tape already lacks the issues the covers retire, so a package that still
# overflows a row by e needs (retired there) + e retirements, and a row only grows.
RETIRED = [(1, "alu", ["+", 1, 2, 3]), (15, "alu", ["-", 4, 5, 6]), (19, "load", ["const", 7, 5])]


def test_cut_counts_retirements_already_made_on_the_row():
    assert priced_chain.strengthen({}, RETIRED, [(15, "alu", 1)]) == {("alu", 15): 2}
    assert priced_chain.strengthen({}, RETIRED, [(9, "flow", 1)]) == {("flow", 9): 1}


def test_cut_replaces_a_weaker_row_and_keeps_the_others():
    required = {("alu", 15): 1, ("load", 19): 1}
    assert priced_chain.strengthen(required, RETIRED, [(15, "alu", 2)]) == {("alu", 15): 3, ("load", 19): 1}


def test_cut_that_does_not_strengthen_is_none():
    assert priced_chain.strengthen({("alu", 15): 3}, RETIRED, [(15, "alu", 1)]) is None
    assert priced_chain.strengthen({("alu", 15): 2}, RETIRED, [(15, "alu", 1)]) is None


def test_rows_are_sorted_engine_tick_count():
    assert priced_chain.as_rows({("load", 19): 1, ("alu", 15): 2}) == (("alu", 15, 2), ("load", 19, 1))


def stub_passes(monkeypatch, recovers, blocked):
    """Covers record the requirement; recovery succeeds when `recovers(required)` is true."""
    calls = []

    def materialize(tape, deterministic_time, required=()):
        calls.append(required)
        if any(count > 9 for _, _, count in required):
            raise H.RequiredRowsUnavailable({"status": "INFEASIBLE", "required": required, "deterministic_time": 0})
        removed = [(tick, engine, ["-", 0, 0, 0]) for engine, tick, count in required for _ in range(count)]
        return {"covers": required}, {"status": "OPTIMAL", "removed": removed}

    def discover(covers):
        lanes = 14 if recovers(covers["covers"]) else 0
        return {"recovered": covers["covers"]}, {"removed_arithmetic_lanes": lanes}

    monkeypatch.setattr(priced_chain.header_vector_materialization, "materialize", materialize)
    monkeypatch.setattr(priced_chain.inverse_affine_flow, "discover", discover)
    monkeypatch.setattr(priced_chain.inverse_affine_flow, "blocked", lambda covers: blocked)
    return calls


def test_loop_applies_the_derived_cut_and_recovers(monkeypatch):
    calls = stub_passes(monkeypatch, lambda required: required == (("alu", 15, 1),), [{"overflow": [(15, "alu", 1)]}])
    covers, _, recovered, recovery, tried = priced_chain.select_and_recover({}, 1.0, 8)
    assert calls == [(), (("alu", 15, 1),)]
    assert covers == {"covers": (("alu", 15, 1),)}
    assert recovery["removed_arithmetic_lanes"] == 14
    assert [t["required"] for t in tried] == [[], [["alu", 15, 1]]]


def test_loop_records_a_rejected_cut_once_and_tries_the_next(monkeypatch):
    blocked = [{"overflow": [(15, "alu", n)]} for n in (10, 10, 1)]
    calls = stub_passes(monkeypatch, bool, blocked)
    *_, recovery, tried = priced_chain.select_and_recover({}, 1.0, 8)
    assert calls == [(), (("alu", 15, 10),), (("alu", 15, 1),)]
    assert recovery["removed_arithmetic_lanes"] > 0
    assert [r["status"] for r in tried[0]["rejected_covers"]] == ["INFEASIBLE"]


def test_loop_propagates_failed_rewrite_verification(monkeypatch):
    stub_passes(monkeypatch, bool, [{"overflow": [(15, "alu", 1)]}])
    materialize = H.materialize

    def broken(tape, deterministic_time, required=()):
        if required:
            raise ValueError("final memory differs")
        return materialize(tape, deterministic_time)

    monkeypatch.setattr(H, "materialize", broken)
    with pytest.raises(ValueError, match="final memory differs"):
        priced_chain.select_and_recover({}, 1.0, 8)


def test_loop_that_gives_up_keeps_the_first_attempt(monkeypatch):
    # The cut grows by one each round and never recovers; at the limit the first covers return.
    stub_passes(monkeypatch, lambda required: False, [{"overflow": [(15, "alu", 1)]}])
    covers, _, _, recovery, tried = priced_chain.select_and_recover({}, 1.0, 3)
    assert covers == {"covers": ()}
    assert recovery["removed_arithmetic_lanes"] == 0
    assert [t["required"] for t in tried] == [[], [["alu", 15, 1]], [["alu", 15, 2]], [["alu", 15, 3]]]


def test_loop_without_a_cut_keeps_the_first_attempt(monkeypatch):
    stub_passes(monkeypatch, lambda required: False, [])
    covers, _, _, _, tried = priced_chain.select_and_recover({}, 1.0, 8)
    assert covers == {"covers": ()} and len(tried) == 1


def stub_chain(monkeypatch, recovers):
    """Every pass of `run` stubbed: a fake certificate, identity passes, and a select recovery
    that succeeds only when `recovers`."""
    from types import SimpleNamespace

    tape = {"instrs": [{"alu": [["+", 1, 1, 1]]}] * 12}
    certificate = SimpleNamespace(prices=(), project_valu_shift=True)
    monkeypatch.setattr(
        priced_chain,
        "certificate_for",
        lambda source, budget: (certificate, {"status": "capacity_infeasible", "certificate": {}}),
    )
    monkeypatch.setattr(
        priced_chain.priced_port_materialization, "select", lambda t, *a, **k: (t, {"removed_issues": 0})
    )
    monkeypatch.setattr(priced_chain.priced_port_materialization, "early_uniform", lambda t, prices: (t, {}))
    monkeypatch.setattr(priced_chain.startup_port_exchange, "exchange", lambda t, prices: (t, {}))
    monkeypatch.setattr(
        priced_chain.header_vector_materialization,
        "materialize",
        lambda t, **k: (t, {"status": "OPTIMAL", "removed": []}),
    )
    lanes = 14 if recovers else 0
    monkeypatch.setattr(
        priced_chain.inverse_affine_flow, "discover", lambda t: (t, {"removed_arithmetic_lanes": lanes})
    )
    monkeypatch.setattr(priced_chain.inverse_affine_flow, "blocked", lambda t: [])
    return tape


def test_a_chain_whose_recovery_fails_reports_it(monkeypatch, tmp_path):
    tape = stub_chain(monkeypatch, recovers=False)
    source = tmp_path / "tape.json"
    source.write_text(json.dumps(tape))
    monkeypatch.setattr(sys, "argv", ["priced_chain", str(source), "--out-dir", str(tmp_path / "chain"), "--no-pooled"])
    assert priced_chain.main() == 1
    report = json.loads((tmp_path / "chain" / "report.json").read_text())
    assert report["recovered"] is False
    assert report["status"] == "recovery_failed"
    assert "c6" in report["stages"]


def test_diagnostic_failure_does_not_erase_failed_recovery(monkeypatch, tmp_path):
    tape = stub_chain(monkeypatch, recovers=False)

    def broken(*args):
        raise ValueError("pooled verification failed")

    monkeypatch.setattr(priced_chain.pooled_physical_record, "record", broken)
    with pytest.raises(ValueError, match="pooled verification failed"):
        priced_chain.run(tape, tmp_path / "chain")
    report = json.loads((tmp_path / "chain" / "report.json").read_text())
    assert report["status"] == "recovery_failed" and report["recovered"] is False
    assert report["stages"]["c5"]["removed_arithmetic_lanes"] == 0


def test_a_recovered_chain_is_done(monkeypatch, tmp_path):
    tape = stub_chain(monkeypatch, recovers=True)
    report = priced_chain.run(tape, tmp_path / "chain", pooled=False)
    assert report["recovered"] is True
    assert report["status"] == "done"
