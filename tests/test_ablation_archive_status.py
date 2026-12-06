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
