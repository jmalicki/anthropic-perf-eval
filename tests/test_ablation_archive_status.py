"""Historical native objective reports can predate scope and gap provenance."""

import pytest

from scripts.analyze_ablation import print_arm_detail, print_summary_table


@pytest.mark.parametrize(
    "metadata, solver_label, verified_time",
    [
        ({}, "PROOF UNVERIFIED", False),
        ({"lb_scope_version": 1, "lb_cycles": 11}, "PROOF UNVERIFIED", False),
        ({"lb_scope_version": 1, "lb_scope": "local_window"}, "OPTIMAL (scope local_window)", False),
        ({"lb_scope_version": 1}, "OPTIMAL", True),
    ],
)
def test_saved_ablation_optimum_provenance(metadata, solver_label, verified_time, capsys):
    record = {
        "arm_name": "historical",
        "solver_status": "OPTIMAL",
        "time_to_optimum": 0.1,
        "makespan": 12,
        "json_data": {"lb_cycles": 12, "total_cycles": 12, "lb_scope": "emission", **metadata},
    }
    print_arm_detail(0, record, True)
    detail = capsys.readouterr().out
    assert f"Solver status: {solver_label}\n" in detail
    assert ("Time to optimum" in detail) == verified_time
    if "lb_scope_version" not in metadata:
        assert "Lower bound cycles" not in detail
        assert "Solver bound unverified" in detail
    print_summary_table([record])
    assert solver_label in capsys.readouterr().out


@pytest.mark.parametrize("current", [False, True])
def test_reanalyze_cli_prints_only_verified_bound_and_gap(tmp_path, current):
    import json
    from pathlib import Path
    import subprocess
    import sys

    archive = tmp_path / "ablation.json"
    arm = {
        "arm_name": "archive",
        "solver_status": "OPTIMAL",
        "extra_args": [],
        "makespan": 12,
        "lb_cycles": 12,
        "lb_scope": "emission",
        "optimality_gap": 0.0,
    }
    if current:
        schedule = tmp_path / "schedule.json"
        schedule.write_text(
            json.dumps({"total_cycles": 12, "lb_cycles": 12, "lb_scope": "emission", "lb_scope_version": 1})
        )
        arm["output_json"] = str(schedule)
    archive.write_text(json.dumps({"results": [arm]}))
    script = Path(__file__).resolve().parents[1] / "scripts/run_ablation.py"
    output = subprocess.check_output([sys.executable, str(script), "--reanalyze", str(archive)], text=True)
    assert "Makespan: 12 cycles" in output
    if current:
        assert (
            "Status: OPTIMAL" in output
            and "Gap: 0.0000" in output
            and "Lower bound: 12 cycles (scope emission)" in output
        )
    else:
        assert "Status: PROOF UNVERIFIED" in output and "OPTIMAL" not in output
        assert "Gap:" not in output and "Lower bound:" not in output
