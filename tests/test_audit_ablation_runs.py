"""Regression fixtures for benchmark and schedule counts across generator versions."""

import json

from scripts.audit_ablation_runs import scan

LOG = """Building SSA kernel with greedy...
  forest_height=10, n_nodes=2047
  batch_size=256, rounds=16
Results:
  Cycles: 3
  Simulator cycles: 4
    PROVED - every store matches the SSA program for all inputs
  PASSED - kernel produces correct output
"""


def test_legacy_pause_wrappers_and_empty_bundle(tmp_path):
    log = tmp_path / "old.log"
    log.write_text(LOG)
    pause = {"flow": [["pause"]]}
    op = {"alu": [["+", 0, 1, 2]]}
    tape = {"forest_height": 10, "rounds": 16, "batch_size": 256, "instrs": [pause, op, {}, op, pause]}
    (tmp_path / "old.kernel.json").write_text(json.dumps(tape))
    (row,) = scan(log)
    assert (row["simulator"], row["schedule"], row["pause_bundles"], row["empty_bundles"]) == (4, 3, 2, 1)
    assert row["priority"] == "historical benchmark"


def test_incomplete_run_cannot_promote_validated_kernel(tmp_path):
    log = tmp_path / "trial.log"
    complete = LOG.replace("Simulator cycles: 4", "Contract: execution graded, memory frame-preserving")
    complete += """
  PASSED - memory contract frame-preserving holds on 4 samples (2 layouts x 2 seeds)
Parameters: max_deterministic_time: 20
status: FEASIBLE
deterministic_time: 21
  Objective: scale=1000000
SSA CP-SAT result: 3 cycles (best_bound: 2000001.0), status Feasible
"""
    log.write_text(complete)
    assert scan(log)[0]["priority"] == "replay record candidate"
    assert scan(log)[0]["bound"] == 2
    for warning in (
        "WARNING: CP-SAT stopped on the wall-clock limit",
        "WARNING: CP-SAT FEASIBLE, incomplete at 21 deterministic time (wall-clock backstop).",
        "WARNING: CP-SAT FEASIBLE, incomplete at 21 deterministic time (early stop).",
    ):
        log.write_text(complete + warning)
        (row,) = scan(log)
        assert row["priority"] == "review evidence"
        assert row["consumed"] == 21


def test_model_proof_is_not_a_simulator_result(tmp_path):
    log = tmp_path / "study.log"
    log.write_text(
        '{"hint_makespan": 50, "makespan": 44, "bound": 44, "status": "OPTIMAL", '
        '"dtime": 3, "dtime_budget": 5, "stopped_on": "optimal"}'
    )
    (row,) = scan(log)
    assert row["priority"] == "model proof only"
    assert row["saved_ticks"] == 6
    assert "simulator" not in row


def test_read_both_cache_formats_without_conflating_schedule_and_score(tmp_path):
    log = tmp_path / "trial.log"
    log.write_text(LOG + "Parameters: max_deterministic_time: 5\nstatus: OPTIMAL\ndeterministic_time: 2\n")
    side = log.with_suffix(".result.json")
    saved = {"cycles": 3, "proved": True, "passed": True, "deterministic": True, "returncode": 0}
    for record in (saved, {**saved, "cycle_format": 2, "cycles": 4, "scheduled_cycles": 3}):
        side.write_text(json.dumps(record))
        (row,) = scan(log)
        assert (row["simulator"], row["schedule"], row["flags"]) == (4, 3, [])
    side.write_text(json.dumps({**saved, "cycle_format": 2, "cycles": 3, "scheduled_cycles": 3}))
    assert "log/cache disagree on simulator" in scan(log)[0]["flags"]
