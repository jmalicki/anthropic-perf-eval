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
    problem = Problem((), (x, y, fx), (
        Provider("base", (), (x, y, fx), Work(flow=5)),
        Provider("make-x", (), (x,), Work(flow=1), ("lease",)),
        Provider("make-y-and-close", (x,), (y, fx), Work(flow=1), ("lease",)),
    ), ("base",), (Setup("lease", Work(flow=2)),))
    result = run(problem)
    assert result["baseline"] == ("base",)
    assert result["covers"] == [("make-x", "make-y-and-close")]
    assert result["objective"] == result["objective_lower"] == 4
    assert result["ties_complete"] and result["higher_count_covers_unresolved"]


def test_exact_types_and_cyclic_definitions_do_not_cover_outputs():
    x, encoded = Port("x", "word"), Port("x", "encoded")
    effect = Port("output", "effect")
    problem = Problem((x,), (effect,), (
        Provider("base", (x,), (effect,), Work(flow=2)),
        Provider("wrong-type", (encoded,), (effect,), Work()),
    ), ("base",))
    assert run(problem)["covers"] == [("base",)]
    with pytest.raises(ValueError, match="typed port"):
        validate_cover(problem, ("wrong-type",))
    problem = Problem((), (effect,), problem.providers + (
        Provider("loop", (effect,), (encoded,), Work()),
    ), ("wrong-type", "loop"))
    with pytest.raises(ValueError, match="cycle"):
        validate_cover(problem, problem.baseline)


def test_tie_truncation_or_timeout_never_discards_baseline():
    x = Port("out", "word")
    problem = Problem((), (x,), tuple(
        Provider(name, (), (x,), Work(load=1)) for name in ("native", "alternate")
    ), ("native",))
    limited = run(problem, tie_limit=1)
    assert not limited["ties_complete"]
    assert limited["baseline"] == ("native",)
    resolved = run(problem)
    assert resolved["ties_complete"]
    assert set(resolved["covers"]) == {("native",), ("alternate",)}
    timeout = run(problem, deterministic_time=0)
    assert timeout["status"] == "UNKNOWN"
    assert timeout["covers"] == [] and timeout["baseline"] == ("native",)
