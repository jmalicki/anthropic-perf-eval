"""Cover semantics independent of the compiler's chosen instruction forms."""

import multiprocessing

import pytest

from solver.count_bounds.providers import Port, Problem, Provider, Setup, Work, solve, validate_cover


def run(problem, **kwargs):
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        return pool.apply(solve, (problem,), kwargs)


def test_multioutput_and_shared_setup():
    x, y = Port("x", "word"), Port("y", "word")
    fx = Port("lease", "observer-effect")
    problem = Problem(
        (),
        (x, y, fx),
        (
            Provider("base", (), (x, y, fx), Work(flow=5)),
            Provider("make-x", (), (x,), Work(flow=1), ("lease",)),
            Provider("make-y-and-close", (x,), (y, fx), Work(flow=1), ("lease",)),
        ),
        ("base",),
        (Setup("lease", Work(flow=2)),),
    )
    result = run(problem)
    assert result["baseline"] == ("base",)
    assert result["covers"] == [("make-x", "make-y-and-close")]
    assert result["objective"] == result["objective_lower"] == 4
    assert result["ties_complete"] and result["higher_count_covers_unresolved"]


def test_exact_types_and_cyclic_definitions_do_not_cover_outputs():
    x, encoded = Port("x", "word"), Port("x", "encoded")
    effect = Port("output", "effect")
    problem = Problem(
        (x,),
        (effect,),
        (
            Provider("base", (x,), (effect,), Work(flow=2)),
            Provider("wrong-type", (encoded,), (effect,), Work()),
        ),
        ("base",),
    )
    assert run(problem)["covers"] == [("base",)]
    with pytest.raises(ValueError, match="typed port"):
        validate_cover(problem, ("wrong-type",))
    problem = Problem(
        (), (effect,), problem.providers + (Provider("loop", (effect,), (encoded,), Work()),), ("wrong-type", "loop")
    )
    with pytest.raises(ValueError, match="cycle"):
        validate_cover(problem, problem.baseline)


def test_tie_truncation_or_timeout_never_discards_baseline():
    x = Port("out", "word")
    problem = Problem(
        (), (x,), tuple(Provider(name, (), (x,), Work(load=1)) for name in ("native", "alternate")), ("native",)
    )
    limited = run(problem, tie_limit=1)
    assert not limited["ties_complete"]
    assert limited["baseline"] == ("native",)
    resolved = run(problem)
    assert resolved["ties_complete"]
    assert set(resolved["covers"]) == {("native",), ("alternate",)}
    timeout = run(problem, deterministic_time=0)
    assert timeout["status"] == "UNKNOWN"
    assert timeout["covers"] == [] and timeout["baseline"] == ("native",)


def test_correlated_scenarios_change_choice_relative_to_static_arm_work():
    from solver.count_bounds.providers import PathEnvelope, Scenario

    first, last = Port("first", "word"), Port("last", "effect")
    problem = Problem(
        (),
        (last,),
        (
            Provider("linear", (), (last,), Work(flow=6)),
            Provider("branch.0", (), (first,), Work(flow=4)),
            Provider("branch.1", (first,), (last,), Work(flow=4)),
        ),
        ("linear",),
    )
    cases = PathEnvelope(
        tuple(
            Scenario(
                f"{name}:{1 - name}",
                (
                    ("linear", Work(flow=6)),
                    ("branch.0", Work(flow=a)),
                    ("branch.1", Work(flow=b)),
                ),
            )
            for name, a, b in ((0, 1, 4), (1, 4, 1))
        ),
        complete=True,
    )
    static = run(problem)
    assert static["covers"] == [("linear",)] and static["objective"] == 6
    dynamic = run(problem, paths=cases)
    assert dynamic["covers"] == [("branch.0", "branch.1")]
    assert dynamic["objective"] == dynamic["objective_lower"] == 5
    assert dynamic["path_coverage_complete"]
    assert dynamic["higher_count_covers_unresolved"]


def test_guarded_paths_charge_only_executed_distinct_setup_users():
    from solver.count_bounds.providers import PathEnvelope, Scenario, SetupCharge

    x, y = Port("x", "word"), Port("y", "effect")
    problem = Problem(
        (),
        (y,),
        (
            Provider("linear", (), (y,), Work(flow=6)),
            Provider("fork", (), (x,), Work(flow=4), ("shared",)),
            Provider("join", (x,), (y,), Work(flow=4), ("shared",)),
        ),
        ("linear",),
        (Setup("shared", Work(flow=2)),),
    )
    paths = PathEnvelope(
        (
            Scenario("linear", (("linear", Work(flow=6)),), requires=("linear",)),
            Scenario(
                "left",
                (("fork", Work(flow=1)),),
                (SetupCharge("shared", Work(flow=2), ("fork", "join")),),
                requires=("fork",),
            ),
            Scenario("right", (("join", Work(flow=2)),), requires=("join",), excludes=("linear",)),
        ),
        complete=True,
    )
    result = run(problem, paths=paths)
    assert result["covers"] == [("fork", "join")]
    assert result["objective"] == 3


def test_incomplete_paths_keep_baseline_and_report_dropped_loop():
    from solver.count_bounds.providers import PathEnvelope, Scenario

    out = Port("out", "word")
    problem = Problem((), (out,), (Provider("native", (), (out,), Work(flow=9)),), ("native",))
    result = run(
        problem,
        paths=PathEnvelope(
            (Scenario("known-input", (("native", Work(flow=2)),)),),
            complete=False,
            unresolved=("no finite bound on the input-dependent loop",),
        ),
    )
    assert result["objective_lower"] == 2 and not result["path_coverage_complete"]
    assert result["unresolved_paths"] == ("no finite bound on the input-dependent loop",)
    result = run(problem, paths=PathEnvelope((), complete=False, unresolved=("unknown target",)))
    assert result["status"] == "UNKNOWN" and result["baseline"] == ("native",)


def test_complete_guarded_paths_reject_an_uncovered_legal_cover():
    from solver.count_bounds.providers import PathEnvelope, Scenario

    out = Port("out", "word")
    problem = Problem(
        (),
        (out,),
        (
            Provider("known", (), (out,), Work(flow=2)),
            Provider("no-path", (), (out,), Work(flow=3)),
        ),
        ("known",),
    )
    paths = (Scenario("known-key", (("known", Work(flow=2)),), requires=("known",)),)
    with pytest.raises(ValueError, match="cover without a scenario"):
        run(problem, paths=PathEnvelope(paths, complete=True))
    result = run(problem, paths=PathEnvelope(paths, complete=False, unresolved=("unknown alternate",)))
    assert result["covers"] == [("no-path",)]
    assert not result["path_coverage_complete"]
    assert result["cover_paths"] == [()]


def test_selection_bound_restricts_proposals_and_preserves_baseline():
    from solver.count_bounds.providers import SelectionBound

    x, y = Port("x", "word"), Port("y", "word")
    problem = Problem(
        (),
        (x, y),
        (
            Provider("x-fast", (), (x,), Work(flow=1)),
            Provider("x-small", (), (x,), Work(flow=3)),
            Provider("y-fast", (), (y,), Work(flow=1)),
            Provider("y-small", (), (y,), Work(flow=4)),
        ),
        ("x-fast", "y-fast"),
    )
    phase = SelectionBound("peak words", (("x-fast", 8), ("y-fast", 8)), maximum=8)
    result = run(problem, selection_bounds=(phase,))
    assert result["baseline"] == problem.baseline
    assert result["objective"] == 4
    assert result["covers"] == [("x-small", "y-fast")]
    impossible = SelectionBound("mixed requirement", (("x-fast", 1), ("y-fast", 1)), minimum=2)
    assert run(problem, selection_bounds=(phase, impossible))["status"] == "INFEASIBLE"


def test_selection_cost_minimizes_worst_row_and_excludes_only_requested_charges():
    from solver.count_bounds.providers import SelectionBound, SelectionCost

    x = Port("x", "word")
    problem = Problem(
        (),
        (x,),
        (
            Provider("fast", (), (x,), Work(flow=1)),
            Provider("balanced", (), (x,), Work(flow=4)),
            Provider("quiet", (), (x,), Work(flow=6)),
        ),
        ("fast",),
    )
    phase_costs = (
        SelectionCost("first", (("fast", 8), ("balanced", 5)), divisor=2),
        SelectionCost("second", (("balanced", 3), ("quiet", 1)), background=1),
    )
    original_order = run(problem, selection_costs=phase_costs)
    assert original_order["objective"] == original_order["objective_lower"] == 1
    assert original_order["covers"] == [("fast",)]
    rank_first = run(problem, selection_costs=phase_costs, cost_first=True)
    assert rank_first["covers"] == [("quiet",)]
    assert rank_first["selection_score"] == 2
    assert rank_first["objective"] == 6 and rank_first["objective_lower"] is None

    excluded = SelectionBound("previous charge", (("quiet", 1),), excluded=(1,))
    next_cover = run(problem, selection_costs=phase_costs, cost_first=True, selection_bounds=(excluded,))
    assert next_cover["covers"] == [("fast",)]
    assert next_cover["selection_score"] == 4 and next_cover["baseline"] == ("fast",)


def test_conditional_selection_bounds_pair_an_address_with_its_setup():
    from solver.count_bounds.providers import SelectionBound

    address = Port("address", "word")
    setup = Port("setup", "setup-mode")
    problem = Problem(
        (),
        (address, setup),
        (
            Provider("basic", (), (address,), Work(flow=4)),
            Provider("full", (), (address,), Work(flow=1)),
            Provider("off", (), (setup,), Work()),
            Provider("on", (), (setup,), Work(flow=2)),
        ),
        ("basic", "off"),
    )
    weights = (("full", 1),)
    bounds = (
        SelectionBound("off", weights, maximum=0, when=("off",)),
        SelectionBound("on", weights, minimum=1, when=("on",)),
    )
    result = run(problem, selection_bounds=bounds)
    assert result["objective"] == 3
    assert result["covers"] == [("full", "on")]
