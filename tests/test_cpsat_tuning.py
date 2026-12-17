"""CP-SAT tuning switches: each flag must reach the solver, and defaults must change nothing.

The switches travel as one JSON object (``cpsat_tuning_json``) from kernel_build_args to
``CpsatTuning`` in Rust. Defaults live in Rust only; ``scheduler_rs.resolve_cpsat_tuning``
reports the effective values, which is what run_options records.
"""

import json
import os
import re
import subprocess
import sys
from typing import Any

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import kernel_build_args  # noqa: E402
import scheduler_rs  # noqa: E402
from scripts import diff_cpsat_models  # noqa: E402
from test_cpsat_hint_complete import check_hint_is_feasible, unhinted_variables  # noqa: E402

SMALL = ["--rounds", "2", "--batch-size", "16", "--cpsat-deterministic-time", "0.3", "--cpsat-time-limit", "100"]


def _parse(argv):
    """Parse generator options the way generate_ssa_kernel.py does."""
    import argparse

    parser = argparse.ArgumentParser()
    kernel_build_args.add_kernel_build_args(parser)
    return parser.parse_args(argv)


def _run(tmp_path, tag, extra, quiet=True):
    """Build in a fresh process; return (stdout+stderr, model path, schedule JSON path, kernel path)."""
    model = tmp_path / f"model_{tag}.pb"
    sched = tmp_path / f"sched_{tag}.json"
    kernel = tmp_path / f"kernel_{tag}.json"
    env = dict(os.environ, CPSAT_EXPORT_MODEL=str(model))
    env.pop("CPSAT_MAX_DETERMINISTIC_TIME", None)
    cmd = [
        sys.executable,
        os.path.join(ROOT, "generate_ssa_kernel.py"),
        "--no-validate",
        "--output-json",
        str(sched),
        "--save-kernel",
        str(kernel),
        *SMALL,
        *extra,
    ]
    if quiet:
        cmd.append("-q")
    result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=110)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    return result.stdout + result.stderr, model, sched, kernel


def _solver_parameters(output):
    """The 'Parameters: ...' line CP-SAT prints for the full-kernel solve (the last solve)."""
    lines = [line for line in output.splitlines() if line.startswith("Parameters:")]
    assert lines, "no CP-SAT parameter line in the output"
    return lines[-1]


def _model_diff(a, b):
    """Differences between two exported solver models (empty list = identical)."""
    return diff_cpsat_models.compare(diff_cpsat_models.load(str(a)), diff_cpsat_models.load(str(b)))


# ----------------------------------------------------------------------------
# Defaults and plumbing
# ----------------------------------------------------------------------------


def test_defaults_come_from_rust_and_are_recorded():
    defaults = json.loads(scheduler_rs.resolve_cpsat_tuning())
    assert defaults["workers"] == 8
    assert defaults["interleave_search"] is True
    assert defaults["compact_precedence"] is True
    assert defaults["makespan_rows"] == "floor"
    assert defaults["issue_hint_target"] is None
    assert defaults["subsolvers"] == [] and defaults["extra_subsolvers"] == [] and defaults["ignore_subsolvers"] == []

    kwargs = kernel_build_args.args_to_build_kwargs(_parse([]), use_git_sha=False)
    assert kwargs["cpsat_tuning_json"] is None, "nothing set: nothing is sent, Rust defaults apply"
    assert json.loads(kwargs["run_options_json"])["cpsat_tuning"] == defaults


def test_every_tuning_option_has_a_cli_flag_and_a_rust_key():
    defaults = json.loads(scheduler_rs.resolve_cpsat_tuning())
    args = _parse([])
    keys = [key for _, key in kernel_build_args.CPSAT_TUNING_OPTIONS]
    assert sorted(keys) == sorted(defaults), "CPSAT_TUNING_OPTIONS and CpsatTuning must list the same keys"
    for dest, _ in kernel_build_args.CPSAT_TUNING_OPTIONS:
        assert getattr(args, dest) is None, f"--{dest.replace('_', '-')} must default to None (Rust owns the default)"


@pytest.mark.deep
def test_native_solver_result_reports_full_kernel_outcome():
    options: dict[str, Any] = {
        "rounds": 2,
        "batch_size": 16,
        "cpsat_workers": 1,
        "cpsat_time_limit": 100,
        "cpsat_deterministic_time": 0.3,
    }
    _, stats = kernel_build_args.build_kernel_with_args(**options)
    assert stats["cpsat_status"] in {"Feasible", "Optimal"}
    assert stats["cpsat_stop"] in {"deterministic budget", "proved"}
    assert stats["cpsat_deterministic_time"] >= 0
    assert stats["cpsat_variables"] > 0
    assert stats["cpsat_constraints"] > 0

    # A subsequent greedy build must not inherit a previous solver response.
    _, greedy_stats = kernel_build_args.build_kernel_with_args(**options, use_greedy=True)
    assert "cpsat_status" not in greedy_stats

    options["cpsat_deterministic_time"] = 0.000001
    with pytest.raises(RuntimeError, match=r"Unknown, deterministic budget, .* deterministic time consumed"):
        kernel_build_args.build_kernel_with_args(**options)


def test_search_flags_travel_in_kwargs_and_run_options():
    args = _parse(
        [
            "--cpsat-workers",
            "12",
            "--no-cpsat-interleave",
            "--cpsat-extra-subsolvers",
            "objective_lb_search, reduced_costs",
            "--cpsat-ignore-subsolvers",
            "rnd_cst_lns",
        ]
    )
    kwargs = kernel_build_args.args_to_build_kwargs(args, use_git_sha=False)
    sent = json.loads(kwargs["cpsat_tuning_json"])
    assert sent == {
        "workers": 12,
        "interleave_search": False,
        "extra_subsolvers": ["objective_lb_search", "reduced_costs"],
        "ignore_subsolvers": ["rnd_cst_lns"],
    }
    recorded = json.loads(kwargs["run_options_json"])["cpsat_tuning"]
    assert recorded["workers"] == 12 and recorded["interleave_search"] is False
    assert recorded["extra_subsolvers"] == ["objective_lb_search", "reduced_costs"]
    assert recorded["subsolvers"] == [], "unset keys are recorded with their default"

    overridden = kernel_build_args.args_to_build_kwargs(None, use_git_sha=False, cpsat_workers=3)
    assert json.loads(overridden["cpsat_tuning_json"]) == {"workers": 3}


@pytest.mark.deep
@pytest.mark.parametrize(
    "bad",
    [
        '{"wrokers": 4}',
        '{"workers": 0}',
        '{"workers": 10001}',
        '{"workers": "8"}',
        "[1]",
        '{"extra_subsolvers": ["objective_lb"]}',
    ],
)
def test_binding_rejects_bad_tuning(bad):
    with pytest.raises(ValueError, match="cpsat"):
        scheduler_rs.resolve_cpsat_tuning(bad)
    with pytest.raises(ValueError, match="cpsat"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=10,
            n_nodes=2047,
            batch_size=16,
            rounds=2,
            verbose=False,
            use_cpsat=True,
            cpsat_tuning_json=bad,
        )


@pytest.mark.parametrize("argv", [["--cpsat-workers", "0"], ["--cpsat-workers", "many"], ["--cpsat-workers", "10001"]])
def test_cli_rejects_bad_worker_counts(argv):
    with pytest.raises(SystemExit):
        _parse(argv)


# ----------------------------------------------------------------------------
# The flags reach the solver
# ----------------------------------------------------------------------------


@pytest.mark.deep
def test_default_solver_parameters_are_unchanged(tmp_path):
    output, _, _, _ = _run(tmp_path, "default", [], quiet=False)
    params = _solver_parameters(output)
    assert "num_workers: 8" in params
    assert "interleave_search: true" in params
    assert "subsolvers" not in params


@pytest.mark.deep
def test_search_flags_reach_the_solver(tmp_path):
    output, _, sched, _ = _run(
        tmp_path,
        "tuned",
        [
            "--cpsat-workers",
            "3",
            "--no-cpsat-interleave",
            "--cpsat-extra-subsolvers",
            "objective_lb_search",
            "--cpsat-ignore-subsolvers",
            "rnd_cst_lns",
        ],
        quiet=False,
    )
    params = _solver_parameters(output)
    assert "num_workers: 3" in params
    assert "interleave_search: false" in params
    assert re.search(r'extra_subsolvers: "objective_lb_search"', params)
    assert re.search(r'ignore_subsolvers: "rnd_cst_lns"', params)
    with open(sched) as f:
        recorded = json.load(f)["run_options"]["cpsat_tuning"]
    assert recorded["workers"] == 3 and recorded["interleave_search"] is False


@pytest.mark.deep
def test_search_flags_do_not_change_the_model(tmp_path):
    """Workers and search mode are solver parameters; the model handed over stays the same."""
    _, base, _, _ = _run(tmp_path, "base", [])
    _, tuned, _, _ = _run(tmp_path, "tuned", ["--cpsat-workers", "4", "--no-cpsat-interleave"])
    assert not _model_diff(base, tuned)


@pytest.mark.deep
def test_explicit_defaults_build_the_default_kernel(tmp_path):
    """Passing every default explicitly is the same build as passing nothing."""
    _, base_model, _, base_kernel = _run(tmp_path, "base", [])
    _, same_model, _, same_kernel = _run(tmp_path, "explicit", ["--cpsat-workers", "8", "--cpsat-interleave"])
    assert not _model_diff(base_model, same_model)
    assert base_kernel.read_bytes() == same_kernel.read_bytes()


def _variables(model):
    """name -> (index, lower bound, upper bound) for the named variables of an exported model."""
    return {v.name: (i, v.domain[0], v.domain[-1]) for i, v in enumerate(model.variables) if v.name}


# ----------------------------------------------------------------------------
# Objective
# ----------------------------------------------------------------------------


@pytest.mark.deep
def test_default_objective_has_the_tie_breaker(tmp_path):
    _, model_path, _, _ = _run(tmp_path, "base", [])
    model = diff_cpsat_models.load(str(model_path))
    variables = _variables(model)
    assert len(model.objective.vars) > 1, "makespan plus one completion term per op"
    assert any(name.startswith("shift_chosen_cycle_") for name in variables)
    assert any(c.name == "tie_sum_completion" for c in model.constraints)


@pytest.mark.deep
def test_makespan_only_objective_reaches_the_solver(tmp_path):
    output, model_path, sched, _ = _run(tmp_path, "makespan", ["--cpsat-objective", "makespan"], quiet=False)
    model = diff_cpsat_models.load(str(model_path))
    variables = _variables(model)
    assert list(model.objective.vars) == [variables["makespan"][0]]
    assert list(model.objective.coeffs) == [1]
    assert not any("chosen_cycle" in name for name in variables), "tie-breaker auxiliaries must be gone"
    assert not any(c.name == "tie_sum_completion" for c in model.constraints)
    assert "absolute_gap_limit" not in _solver_parameters(output), "that limit is a fraction of the tie-breaker scale"
    with open(sched) as f:
        data = json.load(f)
    assert data["run_options"]["cpsat_tuning"]["objective"] == "makespan"
    # The bound is reported in cycles (no scale factor to divide out).
    assert 0 < data["lb_cycles"] <= data["total_cycles"]


@pytest.mark.deep
def test_explicit_default_objective_is_the_default_model(tmp_path):
    _, base, _, _ = _run(tmp_path, "base", [])
    _, same, _, _ = _run(tmp_path, "explicit", ["--cpsat-objective", "makespan+tiebreak"])
    assert not _model_diff(base, same)


@pytest.mark.deep
@pytest.mark.timeout(600)
def test_lane_model_reaches_the_model_and_run_options(tmp_path):
    """--cpsat-lane-model: free is the default model; the others add their rows and are recorded.
    The row shapes themselves are checked in tests/test_cpsat_lane_model.py."""
    _, base, _, _ = _run(tmp_path, "base", [])
    _, free, _, _ = _run(tmp_path, "free", ["--cpsat-lane-model", "free"])
    assert not _model_diff(base, free)
    _, model_path, sched, _ = _run(tmp_path, "sp", ["--cpsat-lane-model", "sorted-pinned"])
    names = [c.name for c in diff_cpsat_models.load(str(model_path)).constraints]
    assert any(name.startswith("lane_order_") for name in names)
    assert any(name.startswith("lane_pin_") for name in names)
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_tuning"]["lane_model"] == "sorted-pinned"
    with pytest.raises(SystemExit):
        _parse(["--cpsat-lane-model", "sorted_pinned"])


@pytest.mark.deep
@pytest.mark.timeout(600)
def test_explicit_off_lane_compaction_is_the_default_model(tmp_path):
    """--no-cpsat-lane-compaction is the same model as omitting the switch, and the switch on
    removes rows (tests/test_cpsat_lane_compaction.py checks which) and is recorded."""
    sorted_lanes = ["--cpsat-lane-model", "sorted"]
    _, base, _, _ = _run(tmp_path, "base", sorted_lanes)
    _, off, _, _ = _run(tmp_path, "off", [*sorted_lanes, "--no-cpsat-lane-compaction"])
    assert not _model_diff(base, off)
    _, on, sched, _ = _run(tmp_path, "on", [*sorted_lanes, "--cpsat-lane-compaction"])
    assert len(diff_cpsat_models.load(str(on)).constraints) < len(diff_cpsat_models.load(str(base)).constraints)
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_tuning"]["lane_compaction"] is True


def _hints(model):
    return dict(zip(model.solution_hint.vars, model.solution_hint.values))


def _cycle_slack(model):
    """Upper bound minus greedy hint for every op cycle variable (c0, c1, ...)."""
    hints = _hints(model)
    return [
        ub - hints[i] for name, (i, _, ub) in _variables(model).items() if re.fullmatch(r"c\d+", name) and i in hints
    ]


# ----------------------------------------------------------------------------
# Greedy ALAP cap and horizon
# ----------------------------------------------------------------------------


@pytest.mark.deep
def test_default_alap_is_not_hint_restricted(tmp_path):
    _, model_path, sched, _ = _run(tmp_path, "base", [])
    slack = _cycle_slack(diff_cpsat_models.load(str(model_path)))
    assert slack and max(slack) > 15
    with open(sched) as f:
        assert json.load(f)["lb_scope"] == "emission"


@pytest.mark.deep
def test_alap_slack_reaches_the_model(tmp_path):
    _, model_path, sched, _ = _run(tmp_path, "slack5", ["--cpsat-greedy-alap-slack", "5"])
    slack = _cycle_slack(diff_cpsat_models.load(str(model_path)))
    assert slack and max(slack) == 5
    with open(sched) as f:
        recorded = json.load(f)
    assert recorded["run_options"]["cpsat_tuning"]["greedy_alap_slack"] == 5
    assert recorded["lb_scope"] == "greedy_alap_restricted"


@pytest.mark.deep
def test_alap_cap_can_be_switched_off(tmp_path):
    _, model_path, sched, _ = _run(tmp_path, "nocap", ["--cpsat-greedy-alap-slack", "none"])
    slack = _cycle_slack(diff_cpsat_models.load(str(model_path)))
    assert max(slack) > 15, "without the cap ALAP comes from the horizon"
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_tuning"]["greedy_alap_slack"] is None


@pytest.mark.deep
def test_horizon_guards_can_be_dropped(tmp_path):
    """The horizon is max(greedy makespan + 20, max-latency critical path, number of ops)."""

    def horizon(tag, extra):
        _, path, sched, _ = _run(tmp_path, tag, extra)
        model = diff_cpsat_models.load(str(path))
        index, _, upper = _variables(model)["makespan"]
        with open(sched) as f:
            recorded = json.load(f)["run_options"]["cpsat_tuning"]
        return upper, _hints(model)[index], model, recorded

    base, greedy_makespan, model, _ = horizon("base", [])
    n_ops = sum(1 for name in _variables(model) if re.fullmatch(r"c\d+", name))
    no_ops, _, _, recorded = horizon("no_ops", ["--no-cpsat-horizon-num-ops"])
    assert recorded["horizon_at_least_num_ops"] is False and recorded["horizon_at_least_max_latency_path"] is True
    no_latency, _, _, recorded = horizon("no_latency", ["--no-cpsat-horizon-max-latency"])
    assert recorded["horizon_at_least_max_latency_path"] is False
    tight, _, _, _ = horizon("tight", ["--no-cpsat-horizon-num-ops", "--no-cpsat-horizon-max-latency"])

    assert base >= n_ops and base > greedy_makespan + 20, "by default one of the guards sets the horizon"
    assert no_latency == max(greedy_makespan + 20, n_ops)
    assert no_ops == base, "at this size the max-latency path is the larger guard"
    assert tight == greedy_makespan + 20


@pytest.mark.deep
def test_explicit_default_slack_and_horizon_are_the_default_model(tmp_path):
    _, base, _, _ = _run(tmp_path, "base", [])
    _, same, _, _ = _run(
        tmp_path,
        "explicit",
        ["--cpsat-greedy-alap-slack", "none", "--cpsat-horizon-num-ops", "--cpsat-horizon-max-latency"],
    )
    assert not _model_diff(base, same)


@pytest.mark.parametrize("argv", [["--cpsat-greedy-alap-slack", "-1"], ["--cpsat-greedy-alap-slack", "wide"]])
def test_cli_rejects_bad_slack(argv):
    with pytest.raises(SystemExit):
        _parse(argv)


def test_slack_none_is_sent_as_null():
    kwargs = kernel_build_args.args_to_build_kwargs(_parse(["--cpsat-greedy-alap-slack", "none"]), use_git_sha=False)
    assert json.loads(kwargs["cpsat_tuning_json"]) == {"greedy_alap_slack": None}
    assert json.loads(kwargs["run_options_json"])["cpsat_tuning"]["greedy_alap_slack"] is None
    with pytest.raises(ValueError, match="greedy_alap_slack"):
        scheduler_rs.resolve_cpsat_tuning('{"greedy_alap_slack": -3}')


# ----------------------------------------------------------------------------
# Makespan interval in the engine cumulatives
# ----------------------------------------------------------------------------

ENGINE_CUMULATIVES = ["cumul_valu", "cumul_alu", "cumul_load", "cumul_store", "cumul_flow"]


def _cumulatives(model):
    return {c.name: c.cumulative for c in model.constraints if c.WhichOneof("constraint") == "cumulative"}


@pytest.mark.deep
def test_makespan_interval_reaches_the_model(tmp_path):
    _, base_path, _, _ = _run(tmp_path, "base", [])
    output, tuned_path, sched, _ = _run(tmp_path, "tail", ["--cpsat-makespan-interval"], quiet=False)
    base, tuned = diff_cpsat_models.load(str(base_path)), diff_cpsat_models.load(str(tuned_path))
    assert "makespan_tail_size" not in _variables(base)
    variables = _variables(tuned)
    makespan_index, _, horizon = variables["makespan"]
    size_index = variables["makespan_tail_size"][0]

    base_cumulatives, tuned_cumulatives = _cumulatives(base), _cumulatives(tuned)
    present = [name for name in ENGINE_CUMULATIVES if name in base_cumulatives]
    assert present, "the model has engine cumulatives"
    tails = set()
    for name in present:
        before, after = base_cumulatives[name], tuned_cumulatives[name]
        assert len(after.intervals) == len(before.intervals) + 1, name
        assert not after.demands[-1].vars and after.demands[-1].offset == after.capacity.offset, (
            f"{name}: the makespan interval takes the whole capacity"
        )
        tails.add(after.intervals[-1])
    assert len(tails) == 1, "one interval shared by all engine cumulatives"
    tail = tuned.constraints[tails.pop()].interval
    assert list(tail.start.vars) == [makespan_index] and tail.start.offset == 0
    assert list(tail.size.vars) == [size_index]
    assert not tail.end.vars and tail.end.offset == horizon, "the interval ends at the horizon"
    # The scratch cumulative is not touched: live intervals may end after the makespan.
    assert len(tuned_cumulatives["cumul_scratch"].intervals) == len(base_cumulatives["cumul_scratch"].intervals)
    # The hint stays complete.
    assert size_index in _hints(tuned)
    assert "solution hint is complete and is feasible" in output
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_tuning"]["makespan_interval"] is True


@pytest.mark.deep
def test_push_tasks_toward_start_reaches_the_solver(tmp_path):
    output, model_path, _, _ = _run(tmp_path, "push", ["--cpsat-push-tasks-toward-start"], quiet=False)
    assert "push_all_tasks_toward_start: true" in _solver_parameters(output)
    _, base_path, _, _ = _run(tmp_path, "base", [])
    assert not _model_diff(base_path, model_path), "a solver parameter, not a model change"


@pytest.mark.deep
def test_makespan_interval_off_is_the_default_model(tmp_path):
    output, base, _, _ = _run(tmp_path, "base", [], quiet=False)
    assert "push_all_tasks_toward_start" not in _solver_parameters(output)
    _, same, _, _ = _run(tmp_path, "explicit", ["--no-cpsat-makespan-interval", "--no-cpsat-push-tasks-toward-start"])
    assert not _model_diff(base, same)


# ----------------------------------------------------------------------------
# Extra cumulative propagators
# ----------------------------------------------------------------------------

PROPAGATOR_PARAMETERS = [
    "use_overload_checker_in_cumulative",
    "use_timetable_edge_finding_in_cumulative",
    "max_num_intervals_for_timetable_edge_finding",
    "use_hard_precedences_in_cumulative",
    "exploit_all_precedences",
]


@pytest.mark.deep
def test_cumulative_propagators_default_to_off(tmp_path):
    output, _, _, _ = _run(tmp_path, "base", [], quiet=False)
    params = _solver_parameters(output)
    for name in PROPAGATOR_PARAMETERS:
        assert name not in params


@pytest.mark.deep
def test_cumulative_propagators_reach_the_solver(tmp_path):
    output, model_path, sched, _ = _run(
        tmp_path,
        "props",
        ["--cpsat-cumulative-propagators", "all", "--cpsat-ttef-max-intervals", "100000"],
        quiet=False,
    )
    params = _solver_parameters(output)
    assert "use_overload_checker_in_cumulative: true" in params
    assert "use_timetable_edge_finding_in_cumulative: true" in params
    assert "max_num_intervals_for_timetable_edge_finding: 100000" in params
    assert "use_hard_precedences_in_cumulative: true" in params
    assert "exploit_all_precedences: true" in params
    with open(sched) as f:
        recorded = json.load(f)["run_options"]["cpsat_tuning"]
    assert recorded["cumulative_propagators"] == kernel_build_args.CUMULATIVE_PROPAGATORS
    assert recorded["timetable_edge_finding_max_intervals"] == 100000
    _, base_path, _, _ = _run(tmp_path, "base", [])
    assert not _model_diff(base_path, model_path), "solver parameters, not a model change"


@pytest.mark.deep
def test_one_propagator_sets_only_its_parameter(tmp_path):
    output, _, _, _ = _run(tmp_path, "overload", ["--cpsat-cumulative-propagators", "overload_checker"], quiet=False)
    params = _solver_parameters(output)
    assert "use_overload_checker_in_cumulative: true" in params
    assert "use_timetable_edge_finding_in_cumulative" not in params
    assert "use_hard_precedences_in_cumulative" not in params


@pytest.mark.deep
def test_hard_precedences_sets_both_solver_parameters(tmp_path):
    """OR-Tools 9.15 builds the precedence list only under exploit_all_precedences."""
    output, _, _, _ = _run(tmp_path, "prec", ["--cpsat-cumulative-propagators", "hard_precedences"], quiet=False)
    params = _solver_parameters(output)
    assert "use_hard_precedences_in_cumulative: true" in params
    assert "exploit_all_precedences: true" in params
    assert "use_overload_checker_in_cumulative" not in params


def test_cli_rejects_unknown_propagators():
    with pytest.raises(SystemExit):
        _parse(["--cpsat-cumulative-propagators", "edge_finding"])
    with pytest.raises(SystemExit):
        _parse(["--cpsat-cumulative-propagators", "all_precedences"])
    with pytest.raises(SystemExit):
        _parse(["--cpsat-ttef-max-intervals", "-5"])
    with pytest.raises(ValueError, match="cpsat"):
        scheduler_rs.resolve_cpsat_tuning('{"cumulative_propagators": ["edge_finding"]}')


# ----------------------------------------------------------------------------
# Redundant rows as optional constraint groups
# ----------------------------------------------------------------------------

CONDITIONAL_MAKESPAN_ROW = re.compile(r"makespan_ge_(c|valu|shifted|select_fma|select_vselect)_\d+$")


def _constraint_names(model):
    return [c.name for c in model.constraints]


@pytest.mark.parametrize(
    "ablation",
    [
        "disable-makespan-floor",
        "disable-launch-bound",
        "disable-pooled-issue",
        "disable-makespan-bounds",
        "disable-issue-windows",
        "disable-issue-flow",
        "disable-issue-windows-and-flow",
    ],
)
def test_debug_ablation_preserves_the_configured_bounds(ablation):
    args = _parse(["--debug-ablation", ablation])
    kwargs = kernel_build_args.args_to_build_kwargs(args, use_git_sha=False)
    assert json.loads(kwargs["cpsat_tuning_json"]) == {"debug_ablation": ablation}
    tuning = json.loads(kwargs["run_options_json"])["cpsat_tuning"]
    assert tuning == {**json.loads(scheduler_rs.resolve_cpsat_tuning()), "debug_ablation": ablation}


def test_new_constraint_groups_are_listed():
    names = scheduler_rs.optional_constraint_group_names()
    assert "conditional_makespan" in names and "flow_cumulative" in names
    assert scheduler_rs.OptionalConstraintGroup.from_str("conditional_makespan").name == "conditional_makespan"
    assert scheduler_rs.OptionalConstraintGroup.flow_cumulative.name == "flow_cumulative"


@pytest.mark.deep
def test_conditional_makespan_rows_can_be_left_out(tmp_path):
    raw = ["--no-cpsat-compact-precedence"]
    _, base_path, _, _ = _run(tmp_path, "base", raw)
    _, lean_path, sched, _ = _run(tmp_path, "lean", [*raw, "--disable-cpsat-constraints", "conditional_makespan"])
    base, lean = diff_cpsat_models.load(str(base_path)), diff_cpsat_models.load(str(lean_path))
    base_rows = [n for n in _constraint_names(base) if CONDITIONAL_MAKESPAN_ROW.match(n)]
    n_ops = sum(1 for name in _variables(base) if re.fullmatch(r"c\d+", name))
    assert len(base_rows) >= n_ops, "at least one row per op by default"
    lean_names = _constraint_names(lean)
    assert not [n for n in lean_names if CONDITIONAL_MAKESPAN_ROW.match(n)]
    assert len(lean.constraints) == len(base.constraints) - len(base_rows), "nothing else changes"
    # What implies them stays.
    assert "makespan_eq_max_cycle" in lean_names
    assert sum(1 for n in lean_names if n.startswith("max_cycle_ge_c_")) == n_ops
    assert len(lean.variables) == len(base.variables)
    with open(sched) as f:
        assert json.load(f)["run_options"]["disabled_cpsat_constraints"] == ["conditional_makespan"]


@pytest.mark.deep
def test_flow_cumulative_can_be_left_out(tmp_path):
    _, base_path, _, _ = _run(tmp_path, "base", [])
    _, lean_path, _, _ = _run(tmp_path, "lean", ["--disable-cpsat-constraints", "flow_cumulative"])
    base_names = _constraint_names(diff_cpsat_models.load(str(base_path)))
    lean_names = _constraint_names(diff_cpsat_models.load(str(lean_path)))
    assert "cumul_flow" in base_names and "no_overlap_flow" in base_names
    assert "cumul_flow" not in lean_names and "no_overlap_flow" in lean_names
    assert len(lean_names) == len(base_names) - 1


def test_no_disabled_groups_is_recorded_as_empty():
    kwargs = kernel_build_args.args_to_build_kwargs(_parse([]), use_git_sha=False)
    assert json.loads(kwargs["run_options_json"])["disabled_cpsat_constraints"] == []


# ----------------------------------------------------------------------------
# Linearization, probing and makespan rows
# ----------------------------------------------------------------------------


@pytest.mark.deep
def test_linearization_and_probing_default_to_level_2(tmp_path):
    output, _, _, _ = _run(tmp_path, "default", [], quiet=False)
    params = _solver_parameters(output)
    assert "linearization_level: 2" in params and "cp_model_probing_level: 2" in params


@pytest.mark.deep
def test_linearization_and_probing_reach_the_solver(tmp_path):
    output, model_path, sched, _ = _run(
        tmp_path, "levels", ["--cpsat-linearization-level", "1", "--cpsat-probing-level", "0"], quiet=False
    )
    params = _solver_parameters(output)
    assert "linearization_level: 1" in params and "cp_model_probing_level: 0" in params
    _, base_path, _, _ = _run(tmp_path, "base", [])
    assert not _model_diff(base_path, model_path), "solver parameters, not a model change"
    with open(sched) as f:
        recorded = json.load(f)["run_options"]["cpsat_tuning"]
    assert recorded["linearization_level"] == 1 and recorded["probing_level"] == 0


@pytest.mark.parametrize(
    "argv",
    [
        ["--cpsat-linearization-level", "3"],
        ["--cpsat-probing-level", "4"],
        ["--cpsat-makespan-rows", "all"],
        ["--cpsat-makespan-rows", "none"],
        ["--cpsat-makespan-rows", "auto"],
        ["--debug-ablation", "other"],
    ],
)
def test_cli_rejects_bad_levels_and_rows(argv):
    with pytest.raises(SystemExit):
        _parse(argv)


@pytest.mark.deep
def test_floor_is_the_default_model(tmp_path):
    _, base, _, _ = _run(tmp_path, "base", [])
    _, explicit, sched, _ = _run(tmp_path, "floor", ["--cpsat-makespan-rows", "floor"])
    assert not _model_diff(base, explicit)
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_tuning"]["makespan_rows"] == "floor"


@pytest.mark.deep
@pytest.mark.parametrize("flags", [["--transform", "vector-constants-choice"], ["--cpsat-vector-literal-splats"]])
def test_automatic_floor_skips_optional_broadcasts(tmp_path, flags):
    args = ["--merge-hash-stages", *flags]
    _, default, _, _ = _run(tmp_path, "default", args)
    _, off, _, _ = _run(tmp_path, "off", [*args, "--debug-ablation", "disable-makespan-floor"])
    model = diff_cpsat_models.load(str(default))
    assert any(v.name.startswith("vc_alt_") for v in model.variables)
    assert "makespan_ge_launch_service" not in _constraint_names(model)
    assert default.read_bytes() == off.read_bytes()


@pytest.mark.deep
@pytest.mark.parametrize("mode,rounds", [("floor", "3"), ("static", "3"), ("bucketed", "5")])
def test_makespan_rows_reach_the_model(tmp_path, mode, rounds):
    """The rows are added, the hint stays complete and feasible, and the static bound printed
    is at least the capacity floor. Five rounds give static heads in more than one bucket."""
    output, model_path, _, _ = _run(tmp_path, mode, ["--rounds", rounds, "--cpsat-makespan-rows", mode], quiet=False)
    names = {c.name for c in diff_cpsat_models.load(str(model_path)).constraints}
    assert "makespan_ge_static_headtail" in names
    assert any(n.startswith("makespan_rows_") for n in names) == (mode != "floor")
    assert any(n.startswith("prefix_energy_") for n in names) == (mode == "bucketed")
    assert "solution hint is complete and is feasible" in output
    assert "makespan rows cut off the hint" not in output
    bound = re.search(r"Static head/tail bound: makespan >= (\d+) .*capacity floor (\d+)\)", output)
    assert bound and int(bound.group(1)) >= int(bound.group(2))


@pytest.mark.deep
def test_factored_static_projects_to_the_same_rows_and_completes_hints(tmp_path):
    from collections import Counter

    shape = ["--rounds", "3"]
    _, plain_path, _, _ = _run(tmp_path, "static", [*shape, "--cpsat-makespan-rows", "static"])
    output, factored_path, schedule, _ = _run(
        tmp_path, "factored_static", [*shape, "--cpsat-makespan-rows", "factored_static"], quiet=False
    )
    plain = diff_cpsat_models.load(str(plain_path))
    factored = diff_cpsat_models.load(str(factored_path))
    nvars = len(plain.variables)
    assert list(plain.variables) == factored.variables[:nvars]
    assert plain.objective == factored.objective
    original_hint = dict(zip(plain.solution_hint.vars, plain.solution_hint.values, strict=True))
    new_hint = dict(zip(factored.solution_hint.vars, factored.solution_hint.values, strict=True))
    assert {v: h for v, h in new_hint.items() if v < nvars} == original_hint

    definitions = {}
    rows = []
    for row in factored.constraints:
        if row.name.startswith("static_work_definition_"):
            terms = dict(zip(row.linear.vars, row.linear.coeffs, strict=True))
            (aux,) = (index for index in terms if index >= nvars)
            assert terms.pop(aux) == -1 and aux not in definitions
            assert set(terms.values()) == {1}
            assert list(row.linear.domain) == [0, 0] and not row.enforcement_literal
            assert list(factored.variables[aux].domain) == [0, len(terms)]
            assert new_hint[aux] == sum(original_hint[member] for member in terms)
            definitions[aux] = terms
        else:
            rows.append(row)
    assert definitions
    assert len(plain.constraints) == len(rows)
    for original, rewritten in zip(plain.constraints, rows, strict=True):
        if original == rewritten:
            continue
        assert original.name == rewritten.name and original.name.startswith("makespan_rows_")
        assert original.linear.domain == rewritten.linear.domain
        assert original.enforcement_literal == rewritten.enforcement_literal
        expanded = Counter()
        for var, coeff in zip(rewritten.linear.vars, rewritten.linear.coeffs, strict=True):
            for member in definitions.get(var, (var,)):
                expanded[member] += coeff
        expected = Counter()
        for var, coeff in zip(original.linear.vars, original.linear.coeffs, strict=True):
            expected[var] += coeff
        assert {v: c for v, c in expanded.items() if c} == {v: c for v, c in expected.items() if c}, original.name
    assert not unhinted_variables(factored)
    check_hint_is_feasible(factored_path)
    assert "makespan rows cut off the hint" not in output
    assert json.loads(schedule.read_text())["run_options"]["cpsat_tuning"]["makespan_rows"] == "factored_static"


# ----------------------------------------------------------------------------
# Symmetry rows
# ----------------------------------------------------------------------------

SYMMETRY = ["--rounds", "4", "--batch-size", "64"]


@pytest.mark.deep
def test_declared_symmetry_rows_are_an_explicit_restriction(tmp_path):
    _, base, _, _ = _run(tmp_path, "base", SYMMETRY)
    _, explicit, sched, _ = _run(tmp_path, "declared", SYMMETRY + ["--cpsat-symmetry-rows", "declared"])
    assert not any(n.startswith("sym_ord_") for n in _constraint_names(diff_cpsat_models.load(str(base))))
    assert any(n.startswith("sym_ord_") for n in _constraint_names(diff_cpsat_models.load(str(explicit)))), (
        "the instance has declared rows"
    )
    with open(sched) as f:
        declared = json.load(f)
    assert declared["run_options"]["cpsat_tuning"]["symmetry_rows"] == "declared"
    assert declared["lb_scope"] == "declared_symmetry_restricted"


@pytest.mark.deep
def test_symmetry_rows_none_and_checked(tmp_path):
    _, none_path, sched, _ = _run(tmp_path, "none", SYMMETRY)
    with open(sched) as f:
        default = json.load(f)
    assert default["lb_scope"] == "emission"
    assert default["run_options"]["cpsat_tuning"]["symmetry_rows"] == "none"
    names = _constraint_names(diff_cpsat_models.load(str(none_path)))
    assert not any(n.startswith(("sym_ord_", "sym_lex_", "group_sym_")) for n in names)
    _, checked_path, _, _ = _run(tmp_path, "checked", SYMMETRY + ["--cpsat-symmetry-rows", "checked"])
    checked_model = diff_cpsat_models.load(str(checked_path))
    names = _constraint_names(checked_model)
    assert not any(n.startswith(("sym_ord_", "sym_lex_")) for n in names)
    assert any(n.startswith("group_sym_") for n in names), "4x64 has an orbit of identical groups"
    assert checked_model.solution_hint.vars
    assert not unhinted_variables(checked_model)
    check_hint_is_feasible(checked_path)


@pytest.mark.deep
def test_random_seed_reaches_the_solver(tmp_path):
    output, model_path, sched, _ = _run(tmp_path, "seed", ["--cpsat-random-seed", "7"], quiet=False)
    assert "random_seed: 7" in _solver_parameters(output)
    _, base_path, _, _ = _run(tmp_path, "base", [])
    assert not _model_diff(base_path, model_path), "a solver parameter, not a model change"
    with open(sched) as f:
        assert json.load(f)["run_options"]["cpsat_tuning"]["random_seed"] == 7


def test_select_precedence_pairs_opt_in_and_negative_control():
    defaults = json.loads(scheduler_rs.resolve_cpsat_tuning())
    assert defaults["select_precedence_pairs"] is False
    for flag, value in (("--cpsat-select-precedence-pairs", True), ("--no-cpsat-select-precedence-pairs", False)):
        kwargs = kernel_build_args.args_to_build_kwargs(_parse([flag]), use_git_sha=False)
        assert json.loads(kwargs["cpsat_tuning_json"])["select_precedence_pairs"] is value
        assert json.loads(kwargs["run_options_json"])["cpsat_tuning"]["select_precedence_pairs"] is value


@pytest.mark.deep
def test_select_precedence_pairs_preserve_source_guards_and_modes(tmp_path):
    from ortools.sat import cp_model_pb2

    extra = ["--rounds", "3", "--batch-size", "32", "--forest-height", "4", "--cpsat-lane-model", "sorted"]
    _, baseline_path, _, _ = _run(tmp_path, "select_baseline", extra)
    _, off_path, _, _ = _run(tmp_path, "select_off", [*extra, "--no-cpsat-select-precedence-pairs"])
    assert off_path.read_bytes() == baseline_path.read_bytes()
    _, enabled_path, _, _ = _run(tmp_path, "select_enabled", [*extra, "--cpsat-select-precedence-pairs"])
    baseline = cp_model_pb2.CpModelProto.FromString(baseline_path.read_bytes())
    enabled = cp_model_pb2.CpModelProto.FromString(enabled_path.read_bytes())
    assert [v.name for v in baseline.variables] == [v.name for v in enabled.variables]
    expected = set()
    source_rows = 0
    for ct in baseline.constraints:
        row = ct.linear
        if not ct.HasField("linear") or len(row.vars) != 3 or sorted(row.coeffs) != [-1, -1, 1]:
            continue
        terms = dict(zip(row.vars, row.coeffs, strict=True))
        modes = [
            i
            for i, k in terms.items()
            if k == -1 and baseline.variables[i].name.startswith(("select_fma_extra_", "select_choice_"))
        ]
        if len(modes) != 1 or len(row.domain) != 2 or row.domain[1] != (1 << 63) - 1:
            continue
        mode = modes[0]
        source = next(i for i, k in terms.items() if k == -1 and i != modes[0])
        dest = next(i for i, k in terms.items() if k == 1)
        guards = tuple(sorted(ct.enforcement_literal))
        expected.add((source, dest, guards, row.domain[0]))
        expected.add((source, dest, tuple(sorted((*guards, mode))), row.domain[0] + 1))
        source_rows += 1
    actual = set()
    for ct in enabled.constraints:
        if not ct.name.startswith(("select_pair_", "cse_select_pair_")):
            continue
        terms = dict(zip(ct.linear.vars, ct.linear.coeffs, strict=True))
        assert sorted(terms.values()) == [-1, 1]
        source = next(i for i, k in terms.items() if k == -1)
        dest = next(i for i, k in terms.items() if k == 1)
        actual.add((source, dest, tuple(sorted(ct.enforcement_literal)), ct.linear.domain[0]))
    assert source_rows == 44
    assert len(actual) == 88
    assert actual == expected
    del enabled.constraints[-88:]
    assert enabled == baseline


@pytest.mark.deep
def test_select_precedence_pairs_zero_selects(tmp_path):
    from ortools.sat import cp_model_pb2

    extra = ["--rounds", "1", "--batch-size", "16", "--forest-height", "4"]
    _, baseline_path, _, _ = _run(tmp_path, "no_select_baseline", extra)
    _, enabled_path, _, _ = _run(tmp_path, "no_select_enabled", [*extra, "--cpsat-select-precedence-pairs"])
    baseline = cp_model_pb2.CpModelProto.FromString(baseline_path.read_bytes())
    enabled = cp_model_pb2.CpModelProto.FromString(enabled_path.read_bytes())
    assert not any(ct.name.startswith(("select_pair_", "cse_select_pair_")) for ct in enabled.constraints)
    assert baseline == enabled


def test_terminal_store_bound_is_enabled_by_default():
    defaults = json.loads(scheduler_rs.resolve_cpsat_tuning())
    assert defaults["terminal_store_bound"] is True
    kwargs = kernel_build_args.args_to_build_kwargs(_parse(["--cpsat-terminal-store-bound"]), use_git_sha=False)
    assert json.loads(kwargs["cpsat_tuning_json"]) == {"terminal_store_bound": True}
    with pytest.raises(SystemExit):
        _parse(["--no-cpsat-terminal-store-bound"])
    with pytest.raises(
        ValueError, match="omit terminal_store_bound=false and use --debug-ablation disable-pooled-issue"
    ):
        scheduler_rs.resolve_cpsat_tuning('{"terminal_store_bound": false}')


def test_flow_pair_bound_opt_in():
    defaults = json.loads(scheduler_rs.resolve_cpsat_tuning())
    assert defaults["flow_pair_bound"] is False
    for flag, value in (("--cpsat-flow-pair-bound", True), ("--no-cpsat-flow-pair-bound", False)):
        kwargs = kernel_build_args.args_to_build_kwargs(_parse([flag]), use_git_sha=False)
        assert json.loads(kwargs["cpsat_tuning_json"])["flow_pair_bound"] is value
        assert json.loads(kwargs["run_options_json"])["cpsat_tuning"]["flow_pair_bound"] is value


def _check_flow_pair_bound_in_z3(proto, proof):
    from itertools import combinations

    import z3

    clocks = {}

    def var(index):
        if index not in clocks:
            clocks[index] = z3.Int(f"x{index}")
        return clocks[index]

    solver = z3.Solver()
    solver.set(rlimit=100_000)
    premises = set()
    intervals = []
    for member in proof["members"]:
        premises.update(member["mode_rows"])
        premises.update(i for i in member["mode_channel_rows"] if i is not None)
        premises.update(member["tail_rows"])
        intervals.extend(member["interval_rows"])
    for index in premises:
        row = proto.constraints[index]
        assert not row.enforcement_literal and row.HasField("linear")
        linear = row.linear
        total = sum(coeff * var(i) for i, coeff in zip(linear.vars, linear.coeffs, strict=True))
        solver.add(
            z3.Or(
                [
                    z3.And(total >= lo, total <= hi)
                    for lo, hi in zip(linear.domain[::2], linear.domain[1::2], strict=True)
                ]
            )
        )
    flow = proto.constraints[proof["flow_cumulative_row"]]
    capacity = flow.cumulative.capacity
    assert not flow.enforcement_literal and not capacity.vars and not capacity.coeffs and capacity.offset == 1
    demands = dict(zip(flow.cumulative.intervals, flow.cumulative.demands, strict=True))
    assert len(set(intervals)) == len(intervals)
    active_events = []
    for index in intervals:
        row = proto.constraints[index]
        demand = demands[index]
        assert not demand.vars and not demand.coeffs and demand.offset == 1
        size = row.interval.size
        assert not size.vars and not size.coeffs and size.offset == 1
        (start,) = row.interval.start.vars
        (guard,) = row.enforcement_literal
        assert guard < 0 and row.interval.start.offset == 0 and list(row.interval.start.coeffs) == [1]
        assert list(row.interval.end.vars) == [start]
        assert list(row.interval.end.coeffs) == [1] and row.interval.end.offset == 1
        active_events.append((var(start), var(~guard) == 0))
    for (start_a, active_a), (start_b, active_b) in combinations(active_events, 2):
        solver.add(z3.Implies(z3.And(active_a, active_b), start_a != start_b))

    makespan = var(proto.objective.vars[0])
    solver.add(makespan < proof["bound"])
    for index, clock in clocks.items():
        domain = proto.variables[index].domain
        solver.add(z3.Or([z3.And(clock >= lo, clock <= hi) for lo, hi in zip(domain[::2], domain[1::2], strict=True)]))
    assert solver.check() == z3.unsat


@pytest.mark.deep
@pytest.mark.parametrize("shape", ["three_round", "five_round", "no_select"])
def test_flow_pair_bound_export(tmp_path, shape):
    import runpy
    from pathlib import Path

    from ortools.sat import cp_model_pb2

    discover = runpy.run_path(str(Path(ROOT) / "docs/research/discover-flow-pairs/discover.py"))["discover"]
    common = [
        "--forest-height",
        "4",
        "--cpsat-workers",
        "1",
        "--cpsat-objective",
        "makespan",
        "--cpsat-random-seed",
        "0",
        "--cpsat-deterministic-time",
        "1",
    ]
    shapes = {
        "three_round": ["--rounds", "3", "--batch-size", "32", "--cpsat-lane-model", "sorted"],
        "five_round": [
            "--rounds",
            "5",
            "--batch-size",
            "32",
            "--n-nodes",
            "31",
            "--execution-contract",
            "graded",
            "--values-only",
            "--merge-hash-stages",
            "--index-form",
            "mirrored",
            "--cached-select",
            "bits-flow",
            "--select-bit-source",
            "path",
            "--cpsat-greedy-alap-slack",
            "none",
            "--cpsat-symmetry-rows",
            "none",
        ],
        "no_select": ["--rounds", "1", "--batch-size", "16"],
    }
    flags = [*common, *shapes[shape]]
    _, original_path, _, _ = _run(tmp_path, "flow_pair_original", flags)
    _, candidate_path, _, _ = _run(tmp_path, "flow_pair_candidate", [*flags, "--cpsat-flow-pair-bound"])
    baseline = cp_model_pb2.CpModelProto.FromString(original_path.read_bytes())
    candidate = cp_model_pb2.CpModelProto.FromString(candidate_path.read_bytes())
    report = discover(baseline)
    proof = report["best"]
    if shape == "three_round":
        assert proof is not None and proof["bound"] == 54
        row = candidate.constraints.pop()
        assert row.name == "flow_pair_makespan_lower_bound" and not row.enforcement_literal
        assert list(row.linear.vars) == list(baseline.objective.vars)
        assert list(row.linear.coeffs) == [1]
        assert list(row.linear.domain) == [proof["bound"], (1 << 63) - 1]
        _check_flow_pair_bound_in_z3(baseline, proof)
    elif shape == "five_round":
        assert proof is not None and proof["bound"] <= report["ordinary_longest_path_bound"]
    else:
        assert proof is None
    assert candidate == baseline


@pytest.mark.deep
def test_debug_ablations_reach_main_pipeline(tmp_path):
    baseline, _, _, _ = _run(tmp_path, "baseline", [], quiet=False)
    names = ["bulk-move", "disable-makespan-floor", "disable-issue-flow", "no-cpsat-compact-precedence"]
    extra = [arg for name in names for arg in ("--debug-ablation", name)]
    mixed, _, schedule, _ = _run(tmp_path, "mixed", extra, quiet=False)

    marker = "[pipeline] Running pass: BulkMoveCompaction"
    assert marker not in baseline
    assert marker in mixed
    options = json.loads(schedule.read_text())["run_options"]
    assert options["enable_bulk_move"] is True
    assert options["cpsat_tuning"]["debug_ablation"] == ["disable-makespan-floor", "disable-issue-flow"]
    assert options["cpsat_tuning"]["compact_precedence"] is False


@pytest.mark.parametrize("rounds,batch,floor", [(5, 32, 79), (1, 16, 17)])
def test_mandatory_issue_window_export(tmp_path, rounds, batch, floor):
    """Each debug control removes only the relevant implied rows from the whole model."""
    from ortools.sat import cp_model_pb2

    flags = [
        "--forest-height",
        "4",
        "--n-nodes",
        "31",
        "--rounds",
        str(rounds),
        "--batch-size",
        str(batch),
        "--execution-contract",
        "graded",
        "--values-only",
        "--merge-hash-stages",
        "--index-form",
        "mirrored",
        "--cached-select",
        "bits-flow",
        "--select-bit-source",
        "path",
        "--cpsat-workers",
        "1",
        "--cpsat-objective",
        "makespan",
        "--cpsat-greedy-alap-slack",
        "none",
        "--cpsat-symmetry-rows",
        "none",
        "--no-validate",
    ]

    def export(*ablations):
        extra = [arg for name in ablations for arg in ("--debug-ablation", name)]
        path = tmp_path / f"{'-'.join(ablations) or 'default'}.pb"
        env = dict(os.environ, CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(path))
        result = subprocess.run(
            [sys.executable, os.path.join(ROOT, "generate_ssa_kernel.py"), *flags, *extra],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=110,
        )
        assert "CP-SAT export-only" in result.stderr, result.stdout + result.stderr
        return cp_model_pb2.CpModelProto.FromString(path.read_bytes())

    candidate = export()
    original = export("disable-makespan-floor")
    (row_index,) = [idx for idx, row in enumerate(candidate.constraints) if row.name == "makespan_ge_static_headtail"]
    row = candidate.constraints.pop(row_index)
    assert list(row.linear.domain) == [floor, (1 << 63) - 1]
    assert not row.enforcement_literal
    assert list(row.linear.vars) == list(original.objective.vars)
    assert list(row.linear.coeffs) == [1]
    assert candidate == original
    candidate.constraints.insert(row_index, row)

    # The terminal store proof adds three more rows when it succeeds.
    whole = {"pooled_issue_alu_valu", "pooled_issue_alu_valu_flow"}
    pooled = whole.copy()
    pooled.update(
        f"pooled_issue_{side}{suffix}"
        for side in ("startup", "drain", "both")
        for suffix in ("", "_flow", "_full_flow")
    )
    if "makespan_ge_terminal_store_service" in _constraint_names(candidate):
        pooled.update(
            {"makespan_ge_terminal_store_service", "pooled_issue_terminal", "pooled_issue_terminal_full_flow"}
        )

    assert export("disable-makespan-floor", "disable-pooled-issue") == export("disable-makespan-bounds")
    assert export("disable-issue-windows", "disable-issue-flow") == export("disable-issue-windows-and-flow")
    flow_rows = {name for name in pooled if name.endswith("_flow")}
    launch = {"makespan_ge_launch_service"} & set(_constraint_names(candidate))
    pooled.update(launch)
    assert export("disable-issue-windows", "disable-launch-bound") == export("disable-issue-windows")
    for source, ablation, removed in (
        (candidate, "disable-launch-bound", launch),
        (original, "disable-makespan-bounds", pooled),
        (candidate, "disable-pooled-issue", pooled),
        (candidate, "disable-issue-flow", flow_rows),
        (candidate, "disable-issue-windows", pooled - whole),
        (candidate, "disable-issue-windows-and-flow", pooled - {"pooled_issue_alu_valu"}),
    ):
        model = cp_model_pb2.CpModelProto()
        model.CopyFrom(source)
        indexes = [i for i, ct in enumerate(model.constraints) if ct.name in removed]
        assert len(indexes) == len(removed)
        assert {model.constraints[i].name for i in indexes} == removed
        for i in reversed(indexes):
            del model.constraints[i]
        assert model == export(ablation)
        if ablation == "disable-issue-flow":
            del model.constraints[next(i for i, ct in enumerate(model.constraints) if ct.name == row.name)]
            assert model == export("disable-issue-flow", "disable-makespan-floor", "disable-issue-flow")
