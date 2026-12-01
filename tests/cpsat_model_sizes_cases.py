"""Cases for tests/test_cpsat_model_sizes.py, run in a child pytest (pip OR-Tools cannot share a process with scheduler_rs)."""

from scripts.cpsat_model_sizes import count, load_model, presolve, stats_rows


def _toy_model(path):
    from ortools.sat.python import cp_model

    m = cp_model.CpModel()
    b = [m.new_bool_var(f"b{i}") for i in range(3)]
    x = m.new_int_var(0, 10, "x")
    iv = m.new_interval_var(x, 2, x + 2, "iv")
    m.add_cumulative([iv], [1], 1)
    m.add_bool_or(b)
    m.add(x >= 3).only_enforce_if(b[0])
    m.minimize(x)
    m.export_to_file(str(path))


def test_count_and_presolve(tmp_path):
    path = tmp_path / "toy.pb"
    _toy_model(path)
    row = count(load_model(str(path)))
    assert row["variables"] == 4
    assert row["bool_vars"] == 3 and row["int_vars"] == 1
    assert row["intervals"] == 1
    assert row["by_type"]["cumulative"] == 1 and row["by_type"]["bool_or"] == 1
    assert row["enforced_constraints"] == 1
    pre = presolve(load_model(str(path)))
    assert pre["status"] == "UNKNOWN"  # stopped after presolve
    assert "PresolvedNumVariables" in pre and pre["variables"] == pre["PresolvedNumVariables"]


def test_stats_rows_records_sha(tmp_path):
    path = tmp_path / "toy.pb"
    _toy_model(path)
    [row] = stats_rows([str(path)], do_presolve=False, max_presolve_seconds=10)
    assert row["model"] == "toy.pb" and len(row["sha256"]) == 64
