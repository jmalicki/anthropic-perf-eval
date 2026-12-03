"""Regression checks for reporting and reproducing deterministic-budget experiments."""

import json

import pytest

from scripts.research.levels_table import certified_floor, markdown, seed_summary
from scripts.research.solver_budget import budget_stop


def test_stop_reason_uses_actual_limits():
    assert budget_stop("FEASIBLE", 29.9996, 30, 100.001, 100) == "wall-clock backstop"
    assert budget_stop("FEASIBLE", 99.7733, 20, 950.59, 900) == "wall-clock backstop"
    assert budget_stop("UNKNOWN", 0.143989887, 100, 0.098901, 0.1) == "early stop"
    assert budget_stop("FEASIBLE", 29.9996, 30, 40, 100) == "early stop"
    assert budget_stop("FEASIBLE", 31, 30, 40, 100) == "dtime"
    assert budget_stop("INFEASIBLE", 0.5, 30, 100.001, 100) == "proof"


def test_seed_summary_omits_incomplete_runs_and_renders_consumed_time():
    def run(best, bound, used, *, complete=True):
        return {
            "status": "FEASIBLE",
            "best": best,
            "bound": bound,
            "dtime_used": used,
            "dtime_to_best": used,
            "dtime_to_optimal": None,
            "complete": complete,
            "stopped_on": "dtime" if complete else "wall-clock backstop",
        }

    runs = [run(999, 85, 3.25, complete=False), run(54, 47, 30), run(55, 49, 32)]
    summary = seed_summary(runs)
    assert summary["best_min"] == 54
    assert summary["best_median"] == 54.5
    assert summary["bound_max"] == 49
    assert summary["dtime_used_median"] == 31
    row = {
        **runs[0],
        "level": 5,
        "step": "arm",
        "variables": 1,
        "domain_width": 4,
        "constraints": 0,
        "intervals": 0,
    }
    assert "FEASIBLE (incomplete at 3.25 dtime: wall-clock backstop)" in markdown([row])
    result = markdown([{**row, "seeds": summary}])
    assert "2/3 complete, 0 OPTIMAL" in result
    assert "incomplete at 3.25 dtime" in result
    assert "min 54 / med 54.5 | 49 | 31" in result
    assert "999" not in result


def test_floor_rejects_an_unchecked_or_mismatched_export(tmp_path):
    path = tmp_path / "floor.json"
    step = {
        "step": "7. floor",
        "lb": 53,
        "certificate": str(path),
        "pb_sha256": "model",
        "graph_sha256": "graph",
    }
    cert = {"lp_bound": 53, "certificate_at": 52, "certificate": {"valid": True}, "ssa_sha256": "graph"}
    path.write_text(json.dumps(cert))
    assert certified_floor(step, "model") == 53
    with pytest.raises(ValueError, match="model SHA-256 differs"):
        certified_floor(step, "other model")
    for change in (
        {"lp_bound": 54},
        {"certificate_at": 51},
        {"certificate": {"valid": False}},
        {"ssa_sha256": "other graph"},
    ):
        path.write_text(json.dumps({**cert, **change}))
        with pytest.raises(ValueError, match="does not verify"):
            certified_floor(step, "model")
