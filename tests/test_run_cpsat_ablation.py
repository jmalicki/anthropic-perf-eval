"""scripts/run_cpsat_ablation.py: instance and configuration parsing, log analysis, tables."""

import argparse
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scripts import run_cpsat_ablation as ablation  # noqa: E402

SOLVE_LOG = """\
Starting CP-SAT solver v9.15.9999
Parameters: max_deterministic_time: 0.1 num_workers: 1
#1       0.10s best:999 next:[1,2] section_solve
CpSolverResponse summary:
status: OPTIMAL
walltime: 0.2
deterministic_time: 0.05

Starting CP-SAT solver v9.15.9999
Parameters: max_deterministic_time: 20 interleave_search: true num_workers: 8
The solution hint is complete and is feasible.
#Bound   1.05s best:inf   next:[1.6300251e+09,6.09015673e+09] initial_domain
#1       1.05s best:1.94013358e+09 next:[1.6300251e+09,1.93013358e+09] complete_hint
10 full problem subsolvers: [core, default_lp, fixed, max_lp, max_lp_sym, no_lp, pseudo_costs, quick_restart]
#Bound   2.43s best:1.94013358e+09 next:[1.63869177e+09,1.93013358e+09] max_lp_sym
#2       2.77s best:1.93013351e+09 next:[1.6400251e+09,1.93013351e+09] no_lp [hint]
#3       5.88s best:1.93013167e+09 next:[1.64003054e+09,1.93013167e+09] rnd_var_lns (d=5.00e-01)
#Bound  40.00s best:1.93013167e+09 next:[1.64003054e+09,1.93013167e+09] reduced_costs
CpSolverResponse summary:
status: FEASIBLE
objective: 1930131671
best_bound: 1640030542
conflicts: 0
branches: 8898
walltime: 80.0
usertime: 80.0
deterministic_time: 60.0

  Objective: scale=10000000, so makespan is leading digits (floor(1930131671/10000000)= 193), tie-breaker in lower digits
SSA CP-SAT result: 193 cycles (greedy was 194), 180 VALU ops shifted
    PROVED - every store matches the SSA program for all inputs
  PASSED - kernel produces correct output
"""


def test_parse_instance():
    assert ablation.parse_instance("4x64", 20.0) == {"rounds": 4, "batch_size": 64, "budget": 20.0, "name": "4r_b64"}
    assert ablation.parse_instance("16x256@60", 20.0)["budget"] == 60.0
    for bad in ["4", "4x12", "x64", "4x0", "4x64@"]:
        with pytest.raises(argparse.ArgumentTypeError):
            ablation.parse_instance(bad, 20.0)


def test_only_parallel_search_without_interleave_is_nondeterministic():
    assert not ablation.is_nondeterministic("")
    assert not ablation.is_nondeterministic("--cpsat-workers 16")
    assert ablation.is_nondeterministic("--no-cpsat-interleave")
    assert ablation.is_nondeterministic("--no-cpsat-interleave --cpsat-workers 12")
    assert not ablation.is_nondeterministic("--no-cpsat-interleave --cpsat-workers 1")
    # The last occurrence wins, as in argparse (shared args come first).
    assert ablation.is_nondeterministic("--cpsat-workers 1 --no-cpsat-interleave --cpsat-workers 12")
    assert not ablation.is_nondeterministic("--no-cpsat-interleave --cpsat-workers 12 --cpsat-workers=1")
    assert not ablation.is_nondeterministic("--no-cpsat-interleave --cpsat-interleave --cpsat-workers 12")


@pytest.mark.parametrize(
    "argv",
    [
        ["--config", "base:", "--config", "b:--cpsat-deterministic-time 5"],
        ["--config", "base:", "--config", "b:--cpsat-time-limit=10"],
        ["--config", "base:", "--config", "b:--cpsat-deterministic-t 5"],
        ["--config", "base:", "--config", "b:--round 3"],
        ["--config", "a/b:", "--config", "a_b:--cpsat-workers 2"],
        ["--config", "foo:--no-cpsat-interleave", "--config", "foo__run1:"],
        ["--instances", "2x16@10,2x16@20"],
    ],
)
def test_conflicting_studies_are_rejected_before_running(tmp_path, argv):
    with pytest.raises(SystemExit):
        ablation.main(argv + ["--out-dir", str(tmp_path)])
    assert not list(tmp_path.glob("*.log")), "nothing may run"


def test_log_analysis_uses_the_last_solve(tmp_path):
    result = ablation.analyse_run(SOLVE_LOG, tmp_path / "missing.json", 0, 81.0)
    assert result["status"] == "FEASIBLE"
    assert result["solver_walltime"] == 80.0 and result["deterministic_time"] == 60.0
    assert result["objective_scale"] == 10_000_000
    # Makespan 194 at the hint, 193 from the second solution; the third only improves the tie-breaker.
    assert result["incumbents"] == [(1.05, 194), (2.77, 193)]
    assert result["last_bound_improvement_wall"] == 40.0
    assert result["full_subsolvers"][:2] == ["core", "default_lp"]
    assert result["greedy_cycles"] == 194
    assert result["proved"] and result["passed"] and result["hint_complete"]
    assert not result["wall_clock_limit_hit"]
    assert result["cycles"] is None and "scheduled_cycles" not in result


def test_launch_proof_is_charged_once_in_measurement_and_audit(tmp_path):
    from scripts.reduced_ladder import cpsat_log_summary

    log = SOLVE_LOG.replace("max_deterministic_time: 20", "max_deterministic_time: 19.875")
    log = log.replace("The solution hint", "Initial optimization model\nThe solution hint")
    log += "  CP-SAT launch proof: 0.125000000 deterministic units\n"
    result = ablation.analyse_run(log, tmp_path / "missing.json", 0, 81.0)
    assert result["deterministic_time"] == 60.125
    assert cpsat_log_summary(log)["dtime"] == 60.125
    audit = ablation.parse_run(log, {"budget": 20.0, "deterministic_time": 60.125})
    assert audit["budget"] == 20.0 and audit["consumed"] == 60.125
    assert not any("log/cache disagree" in flag for flag in audit["flags"])
    # A later uncharged solve must not inherit an earlier proof.
    assert ablation.launch_proof_dtime(log + SOLVE_LOG) == 0


def test_gap_status_and_bound_scope_use_schedule_result(tmp_path):
    path = tmp_path / "schedule.json"
    path.write_text(
        json.dumps(
            {
                "total_cycles": 12,
                "ops": [],
                "lb_cycles": 11,
                "lb_scope": "declared_symmetry_restricted",
                "lb_scope_version": 1,
            }
        )
    )
    log = SOLVE_LOG.replace("status: FEASIBLE", "status: OPTIMAL")
    result = ablation.analyse_run(log, path, 0, 81.0)
    assert result["status"] == "FEASIBLE"
    assert result["lb_scope"] == "declared_symmetry_restricted"


def test_archived_optimal_status_does_not_establish_a_proof():
    result = _cell("archive", 12, status="OPTIMAL", lb_cycles=12, lb_scope="emission")
    summary = ablation.summarise([result])
    assert (summary["status"], summary["lb_cycles"], summary["lb_scope"]) == (["PROOF UNVERIFIED"], [], [])
    result["capacity_floor"] = 9
    table = ablation.markdown([result], [ablation.parse_instance("2x256", 1)], [("archive", "")])
    assert "| archive | 12 | 0 | 12 | graded / frame-preserving | PROOF UNVERIFIED | - | - | 9 |" in table
    verified = dict(result, lb_scope_version=1, lb_cycles=11)
    mixed = ablation.summarise([result, verified])
    assert (mixed["lb_cycles"], mixed["lb_scope"]) == ([11], ["emission"])


def test_makespan_only_log_has_scale_one():
    log = (
        SOLVE_LOG.split("\n\n")[1]
        .replace("best:1.94013358e+09", "best:194")
        .replace("best:1.93013351e+09", "best:193")
        .replace("best:1.93013167e+09", "best:193")
    )
    assert ablation.parse_incumbents(ablation.last_solve(log), 1) == [(1.05, 194), (2.77, 193)]


def test_wall_clock_warning_and_failed_validation_are_flagged(tmp_path):
    log = SOLVE_LOG.replace("  PASSED - kernel produces correct output", "  FAILED - kernel produces incorrect output")
    log += "  WARNING: CP-SAT stopped on the wall-clock limit (10s) after 3.0 of 20 deterministic time\n"
    result = ablation.analyse_run(log, tmp_path / "missing.json", 1, 12.0)
    assert result["wall_clock_limit_hit"] and not result["passed"]


def _cell(config, cycles, repeat=0, deterministic=True, **extra):
    cell = {
        "instance": "2r_b256",
        "config": config,
        "options": "",
        "repeat": repeat,
        "deterministic": deterministic,
        "cycle_format": 2,
        "cycles": cycles,
        "scheduled_cycles": cycles,
        "execution_contract": "graded",
        "memory_contract": "frame-preserving",
        "status": "FEASIBLE",
        "lb_cycles": 164,
        "capacity_floor": 163,
        "greedy_cycles": 194,
        "final_incumbent_dtime_estimate": 2.1,
        "final_incumbent_wall": 2.8,
        "deterministic_time": 60.0,
        "solver_walltime": 80.0,
        "peak_live_words": 1129,
        "proved": True,
        "passed": True,
        "wall_clock_limit_hit": False,
        "returncode": 0,
    }
    cell.update(extra)
    return cell


def test_markdown_table_reports_spread_and_invalid_runs():
    instances = [ablation.parse_instance("2x256", 20.0)]
    configs = [("baseline", ""), ("fast", "--no-cpsat-interleave"), ("broken", "--x")]
    results = [
        _cell("baseline", 193),
        _cell("fast", 190, 0, False),
        _cell("fast", 192, 1, False),
        _cell("fast", 191, 2, False),
        _cell("broken", 180, passed=False),
    ]
    table = ablation.markdown(results, instances, configs)
    assert "### 2 rounds, batch 256 (budget 20 deterministic time; greedy hint 194 ticks)" in table
    rows = {
        line.split("|")[1].strip(): [c.strip() for c in line.split("|")]
        for line in table.splitlines()
        if line.startswith("| ") and "Configuration" not in line
    }
    assert rows["baseline"][2] == "193" and rows["baseline"][3] == "0"
    assert rows["baseline"][-2] == "PROVED, PASSED"
    fast = rows["fast (not reproducible)"]
    assert fast[2] == "190 / 191 / 192 (min / median / max of 3 runs)"
    assert fast[3] == "-3..-1"
    assert rows["broken"][-2].startswith("NO")
    assert "- `fast`: `--no-cpsat-interleave`" in table


def test_standard_configs_are_valid_cli_options():
    """Every standard configuration must parse with the generator's own argument parser."""
    import shlex

    import kernel_build_args

    parser = argparse.ArgumentParser()
    kernel_build_args.add_kernel_build_args(parser)
    names = [name for name, _ in ablation.STANDARD_CONFIGS]
    assert names[0] == "baseline" and ablation.STANDARD_CONFIGS[0][1] == ""
    assert len(set(names)) == len(names)
    for name, options in ablation.STANDARD_CONFIGS:
        args = parser.parse_args(shlex.split(options))
        kwargs = kernel_build_args.args_to_build_kwargs(args, use_git_sha=False)
        json.loads(kwargs["run_options_json"])  # tuning accepted by Rust


def test_end_to_end_small_instance(tmp_path, monkeypatch):
    """Two configurations on a tiny instance: results are saved, reused, and tabulated."""
    argv = [
        "--instances",
        "2x16@0.3",
        "--config",
        "baseline:",
        "--config",
        "makespan:--cpsat-objective makespan",
        "--out-dir",
        str(tmp_path),
        "--time-limit",
        "100",
    ]
    assert ablation.main(argv) == 0
    with open(tmp_path / "cpsat_ablation.json") as f:
        data = json.load(f)
    by_config = {r["config"]: r for r in data["results"]}
    assert set(by_config) == {"baseline", "makespan"}
    for result in by_config.values():
        assert result["proved"] and result["passed"] and result["cycles"] > 0
        assert result["lb_cycles"] <= result["scheduled_cycles"]
        assert result["cycle_format"] == 2
        assert result["execution_contract"] == "graded" and result["memory_contract"] == "frame-preserving"
        assert result["solver_version"] and result["config_sha256"] and result["kernel_sha256"]
        assert result["ssa_sha256"] and result["validation_seed"] == 123
        assert result["cpsat_tuning"]["random_seed"] == 1 and result["cpsat_tuning"]["workers"] > 0
    assert by_config["makespan"]["cpsat_tuning"]["objective"] == "makespan"
    assert by_config["makespan"]["objective_scale"] == 1
    table = (tmp_path / "cpsat_ablation.md").read_text()
    assert "| baseline |" in table and "| makespan |" in table
    # Second invocation reuses the saved cells (no solve: the logs are not rewritten).
    stamp = (tmp_path / "2r_b16__baseline.log").stat().st_mtime_ns
    assert ablation.main(argv) == 0
    assert (tmp_path / "2r_b16__baseline.log").stat().st_mtime_ns == stamp
    # A different scheduler_rs build invalidates the saved cells.
    with monkeypatch.context() as patch:
        patch.setattr(ablation, "extension_fingerprint", lambda: "another-build")
        assert ablation.main(argv[:2] + ["--config", "baseline:"] + argv[6:]) == 0
    assert (tmp_path / "2r_b16__baseline.log").stat().st_mtime_ns != stamp
    assert ablation.main(argv + ["--report-only"]) == 0
    # A saved cell measured with another budget is refused, not relabelled.
    with pytest.raises(SystemExit):
        ablation.main(["--instances", "2x16@0.4"] + argv[2:] + ["--report-only"])


def test_invalid_saved_cells_are_solved_again(tmp_path, monkeypatch):
    """A saved cell that hit the wall clock or did not validate is not reused."""
    instance = ablation.parse_instance("2x16@0.3", 20.0)
    calls = []

    def fake_run(cmd, cwd, stdout, stderr, text):
        calls.append(cmd)
        stdout.write("Starting CP-SAT solver\n")
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(ablation.subprocess, "run", fake_run)
    first = ablation.run_cell(instance, "base", "", 0, tmp_path, 100.0, False, "build")
    assert len(calls) == 1 and not first["passed"]
    ablation.run_cell(instance, "base", "", 0, tmp_path, 100.0, False, "build")
    assert len(calls) == 2, "an unvalidated cell must be solved again"


def test_one_validity_rule_everywhere():
    """Proved, passed, clean exit and no wall-clock stop: anything else is not a measurement."""
    good = {
        "cycles": 11,
        "scheduled_cycles": 11,
        "returncode": 0,
        "proved": True,
        "passed": True,
        "wall_clock_limit_hit": False,
    }
    assert ablation.is_valid_measurement(good)
    for key, value in [("returncode", 1), ("proved", False), ("passed", False), ("wall_clock_limit_hit", True)]:
        assert not ablation.is_valid_measurement(dict(good, **{key: value})), key
    instances = [ablation.parse_instance("2x256", 20.0)]
    cell = _cell("baseline", 193, returncode=0, wall_clock_limit_hit=True)
    table = ablation.markdown([cell], instances, [("baseline", "")])
    assert "- INVALID" in table and "NO (1 of 1 not valid)" in table
    assert "| baseline | - | - |" in table


def test_saved_cell_of_another_configuration_is_not_reused(tmp_path, monkeypatch):
    """`a/b` and `a_b` share a file; a saved `a/b` result must not stand in for `a_b`."""
    instance = ablation.parse_instance("2x16@0.3", 20.0)
    calls = []

    def fake_run(cmd, cwd, stdout, stderr, text):
        calls.append(cmd)
        stdout.write("Starting CP-SAT solver\n")
        return type("P", (), {"returncode": 0})()

    monkeypatch.setattr(ablation.subprocess, "run", fake_run)
    monkeypatch.setattr(ablation, "is_valid_measurement", lambda result: True)
    ablation.run_cell(instance, "a/b", "", 0, tmp_path, 100.0, False, "build")
    ablation.run_cell(instance, "a/b", "", 0, tmp_path, 100.0, False, "build")
    assert len(calls) == 1, "the same cell is reused"
    result = ablation.run_cell(instance, "a_b", "", 0, tmp_path, 100.0, False, "build")
    assert len(calls) == 2 and result["config"] == "a_b", "another configuration is solved, not reused"


def test_lp_subsolvers_follow_the_base_linearization_level():
    """fixed and quick_restart inherit the base level: at level 0 they are not LP workers."""
    level0 = "Parameters: max_time_in_seconds: 10 linearization_level: 0 num_workers: 8\n"
    level2 = "Parameters: max_time_in_seconds: 10 linearization_level: 2 num_workers: 8\n"
    assert "fixed" not in ablation.lp_subsolvers(level0)
    assert "fixed" in ablation.lp_subsolvers(level2)
    for log in (level0, level2):
        lp = ablation.lp_subsolvers(log)
        assert "max_lp" in lp and "objective_lb_search" in lp and "no_lp" not in lp


def test_wrapped_scores_and_schedule_bounds_are_distinct(tmp_path):
    schedule = tmp_path / "schedule.json"
    schedule.write_text(
        json.dumps(
            {
                "total_cycles": 193,
                "ops": [],
                "lb_cycles": 193,
                "lb_scope": "emission",
                "lb_scope_version": 1,
            }
        )
    )
    log = SOLVE_LOG.replace("status: FEASIBLE", "status: OPTIMAL")
    log += "  Cycles: 195\n  Contract: execution per-yield-wrapped, memory frame-preserving\n"
    result = ablation.analyse_run(log, schedule, 0, 0)
    assert result["status"] == "OPTIMAL"
    assert result["cycles"] == 195 and result["scheduled_cycles"] == 193
    assert result["final_incumbent_wall"] == 2.77
    instances = [ablation.parse_instance("2x256", 20.0)]
    table = ablation.markdown(
        [_cell("base", 193), _cell("wrapped", 195) | result], instances, [("base", ""), ("wrapped", "")]
    )
    assert "| wrapped | 195 | - | 193 | per-yield-wrapped / frame-preserving | OPTIMAL | 193 |" in table


@pytest.mark.parametrize("reason", ["early stop", "wall-clock backstop"])
def test_incomplete_solver_run_rejected_despite_valid_output(tmp_path, reason):
    schedule = tmp_path / "schedule.json"
    schedule.write_text(json.dumps({"total_cycles": 193, "ops": []}))
    log = SOLVE_LOG + "  Cycles: 193\n  Contract: execution graded, memory frame-preserving\n"
    log += f"  WARNING: CP-SAT FEASIBLE, incomplete at 60.0 deterministic time ({reason}).\n"
    row = ablation.analyse_run(log, schedule, 0, 80)
    assert row["proved"] and row["passed"] and row["cycles"] == 193
    assert row["deterministic_time"] == 60 and reason in row["incomplete_stop"]
    assert row["wall_clock_limit_hit"] == (reason == "wall-clock backstop")
    assert not ablation.is_valid_measurement(row)


def test_legacy_report_requires_explicit_simulator_score(tmp_path):
    saved = _cell("base", 193, budget=60, log="2r_b256__base.log")
    for key in ("cycle_format", "scheduled_cycles", "execution_contract", "memory_contract"):
        del saved[key]
    (tmp_path / "2r_b256__base.result.json").write_text(json.dumps(saved))
    argv = ["--report-only", "--instances", "2x256@60", "--config", "base:", "--out-dir", str(tmp_path)]
    assert ablation.main(argv) == 1
    path = tmp_path / "cpsat_ablation.json"
    row = json.loads(path.read_text())["results"][0]
    assert row["cycles"] is None and row["scheduled_cycles"] == 193
    log_path = tmp_path / saved["log"]
    result_path = tmp_path / "2r_b256__base.result.json"
    log = (
        "Command: python generate_ssa_kernel.py --save-kernel 2r_b256__base.kernel.json\n"
        "forest_height=10, batch_size=256, rounds=2\n"
        "Parameters: max_deterministic_time: 60\n"
        "deterministic_time: 60\n"
        "  Cycles: 193\n  Simulator cycles: 195 (including pauses)\n"
        "  PROVED - every store matches the SSA program for all inputs\n"
        "  PASSED - kernel produces correct output\n"
    )
    for bad in (
        log.replace("PASSED", "FAILED"),
        log.replace("193", "190"),
        log.replace("deterministic_time: 60\n  Cycles", "deterministic_time: 59\n  Cycles"),
        log.replace("max_deterministic_time: 60", "max_deterministic_time: 59"),
        log.replace(".kernel.json", ".kernel.json --no-pause"),
    ):
        log_path.write_text(bad)
        result_path.touch()
        assert ablation.main(argv) == 1
        assert json.loads(path.read_text())["results"][0]["cycles"] is None
    log_path.write_text(log)
    result_path.touch()
    assert ablation.main(argv) == 0
    row = json.loads(path.read_text())["results"][0]
    assert row["cycles"] == 195 and row["scheduled_cycles"] == 193
    # A new invocation overwrote the log before it could replace the result.
    os.utime(log_path, (result_path.stat().st_mtime + 2,) * 2)
    assert ablation.main(argv) == 1


def test_mixed_contract_repeats_have_no_score_or_delta(tmp_path):
    options = "--no-cpsat-interleave"
    for repeat, contract in enumerate(("graded", "per-yield-wrapped")):
        cell = _cell("base", 193 + 2 * repeat, repeat, False, options=options, budget=60, execution_contract=contract)
        stem = ablation.cell_stem({"name": cell["instance"]}, "base", repeat)
        (tmp_path / f"{stem}.result.json").write_text(json.dumps(cell))
    argv = ["--report-only", "--instances", "2x256@60", "--config", f"base:{options}", "--out-dir", str(tmp_path)]
    assert ablation.main(argv + ["--nondeterministic-repeats", "2"]) == 1
    table = (tmp_path / "cpsat_ablation.md").read_text()
    assert "| base (not reproducible) | - | - |" in table
    assert "MIXED CONTRACTS" in table


@pytest.mark.parametrize("arg", ["--emission-plan ", "--transform-plan="])
def test_replacing_plan_in_place_invalidates_cache(tmp_path, monkeypatch, arg):
    plan = tmp_path / "plan.json"
    instance = ablation.parse_instance("2x16@0.3", 20.0)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return ablation.subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(ablation.subprocess, "run", fake_run)
    monkeypatch.setattr(ablation, "is_valid_measurement", lambda result: True)
    for contents in ("[]", "[]", "[1]"):
        plan.write_text(contents)
        ablation.run_cell(instance, "base", arg + str(plan), 0, tmp_path, 100, False, "build")
    assert len(calls) == 2
