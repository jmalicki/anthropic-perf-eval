from scripts.research.native_dispatch_path_bound import solve


def test_unhoisted_fixed_case_fragment_schedule():
    result = solve()
    assert result["status"] == "OPTIMAL"
    assert result["operation_count"] == 66
    assert result["lower_cycles"] == result["cycles"] == 15
    assert len(result["critical_path"]) == 15


def test_unknown_never_reports_witness():
    result = solve(time_limit_seconds=0)
    assert result["status"] == "UNKNOWN"
    assert "cycles" not in result
