"""Independent window-floor checks; CP-SAT stays in a child process."""

from itertools import product
import json
import subprocess
import sys

import pytest

from solver.control_dispatch.schedule import IssueGraph, distance_labels, window_floor


def exact_minimum(graphs, capacities):
    """Enumerate tiny calendars without using the implementation's bounds."""
    sizes = [len(graph.demands) for graph in graphs]
    total = sum(sizes)
    for horizon in range(1, 9):
        for ticks in product(range(horizon), repeat=total):
            offset = 0
            use = {}
            valid = True
            for graph, size in zip(graphs, sizes, strict=True):
                clock = ticks[offset : offset + size]
                offset += size
                if any(clock[b] < clock[a] + lag for a, b, lag in graph.edges):
                    valid = False
                    break
                for t, demands in zip(clock, graph.demands, strict=True):
                    for engine, amount in demands:
                        use[t, engine] = use.get((t, engine), 0) + amount
            if valid and all(n <= capacities[engine] for (_, engine), n in use.items()):
                return horizon
    raise AssertionError("fixture has no schedule in the enumerated horizon")


def test_window_floor_with_shared_work_and_both_engines():
    graph = IssueGraph(
        demands=((("flow", 1),), (("alu", 1),), (("flow", 1),)),
        edges=((0, 1, 1), (1, 2, 1)),
    )
    common = IssueGraph(demands=((("flow", 1),), (("alu", 1),)), edges=((0, 1, 1),))
    caps = {"flow": 1, "alu": 1}
    assert distance_labels(graph) == ([0, 1, 2], [3, 2, 1])
    assert window_floor((graph, common), caps) == 3
    assert exact_minimum((graph, common), caps) == 3


@pytest.mark.parametrize("lag", [0, 1, 2])
@pytest.mark.parametrize("capacity", [1, 2])
def test_window_floor_never_exceeds_enumerated_optimum(lag, capacity):
    graph = IssueGraph(
        demands=((("alu", 1),), (("alu", 1),), (("alu", 1),)),
        edges=((0, 1, lag),),
    )
    common = IssueGraph(demands=((("alu", 1),),), edges=())
    caps = {"alu": capacity}
    assert window_floor((graph, common), caps) <= exact_minimum((graph, common), caps)


def test_positive_dependency_cycle_is_rejected():
    graph = IssueGraph(demands=((("alu", 1),), (("alu", 1),)), edges=((0, 1, 1), (1, 0, 0)))
    with pytest.raises(ValueError, match="positive cycle"):
        window_floor((graph,), {"alu": 1})


def test_boundary_choice_preserves_arm_specific_absolute_deadlines():
    code = r"""
from solver.control_dispatch.boundary import BoundaryArm, check, solve_region
from solver.control_dispatch.schedule import IssueGraph

demands = ((("alu", 1),),) * 2
capacities = {"alu": 1}
arms = tuple(
    BoundaryArm(str(i), ("a", "b"), IssueGraph(demands, (), ((i, 0),)), (0, 0), (1, 1), (i, 1 - i))
    for i in (0, 1)
)
for fixed in ("0", "1", None):
    result, dates = solve_region(arms, capacities, horizon=3, budget=0.1, fixed=fixed)
    assert (result["status"], result["cycles"]) == ("OPTIMAL", 2)
    arm = arms[int(result["selected"])]
    assert dates == list(arm.hint)
    try:
        check(arm, dates[::-1], 2, capacities)
    except ValueError as err:
        assert "absolute issue deadline" in str(err)
    else:
        raise AssertionError("invalid absolute deadline accepted")
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_open_choice_keeps_original_when_it_wins():
    # OR-Tools must never be imported in pytest's parent process.
    code = r"""
import json
from solver.control_dispatch.schedule import IssueGraph, choose_schedule
original = IssueGraph(((('flow', 1),), (('flow', 1),)), ((0, 1, 1),))
changed = IssueGraph(((('flow', 1),), (('flow', 1),), (('flow', 1),)), ((0, 1, 1), (1, 2, 1)))
common = IssueGraph((), ())
rows = []
for choices in ({'original': original}, {'changed': changed}, {'original': original, 'changed': changed}):
    rows.append(choose_schedule(choices, common, {'flow': 1}, horizon=5, budget=0.1))
print(json.dumps(rows))
"""
    result = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True)
    original, changed, opened = json.loads(result.stdout)
    assert [r["status"] for r in (original, changed, opened)] == ["OPTIMAL"] * 3
    assert [r["cycles"] for r in (original, changed, opened)] == [2, 3, 2]
    assert opened["implementation"] == "original"


def test_selector_hint_cannot_remove_a_cheaper_alternative():
    code = r"""
from solver.control_dispatch.schedule import IssueGraph, choose_schedule
# Three unsplittable two-unit jobs take three ticks on a three-unit engine.
# Their window floor is two, tying the genuinely cheaper second choice.
loose = IssueGraph(((('alu', 2),),) * 3, ())
cheap = IssueGraph(((('alu', 1),),) * 2, ((0, 1, 1),))
cycle = IssueGraph(((('alu', 1),),), ((0, 0, 1),))
late_entry = IssueGraph(((('alu', 1),),) * 2, ((0, 1, 1),), ((1, 0),))
for split in (False, True):
    r = choose_schedule({'loose': loose, 'cheap': cheap, 'cycle': cycle, 'late': late_entry}, IssueGraph((), ()),
                        {'alu': 3}, horizon=5, budget=0.2, resource_groups=split, prefer_floor=True)
    assert r['window_bounds']['loose'] == r['window_bounds']['cheap'] == 2
    assert (r['status'], r['cycles'], r['implementation']) == ('OPTIMAL', 2, 'cheap')
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_schedule_hint_transfers_real_clocks_without_pinning_the_arm():
    code = r"""
from dataclasses import replace

from solver.control_dispatch.schedule import IssueGraph, ScheduleHint, choose_schedule

common = IssueGraph(((('flow', 1),),), ())
expensive = IssueGraph(((('flow', 1),),) * 3, ((0, 1, 1), (1, 2, 1)))
cheaper = IssueGraph(((('flow', 1),),), (), ((0, 0),))
capacity = {'flow': 1}
options = dict(horizon=6, budget=0.05, resource_groups=True, prefer_floor=True)

forced = choose_schedule({'expensive': expensive}, common, capacity, **options)
hint = ScheduleHint.from_result(forced)
assert forced['cycles'] == 4
arms = {'expensive': expensive, 'cheap': cheaper}
opened = choose_schedule(arms, common, capacity, start_hint=hint, **options)
assert (opened['status'], opened['cycles'], opened['implementation']) == ('OPTIMAL', 2, 'cheap')
assert opened['shared_ticks'] == [1] and opened['implementation_ticks'] == [0]

for bad, reason in (
    (replace(hint, shared_ticks=()), 'issue coordinates'),
    (replace(hint, shared_ticks=hint.implementation_ticks[:1]), 'engine capacity'),
    (replace(hint, implementation_ticks=hint.implementation_ticks[::-1]), 'issue dependency'),
    (replace(hint, implementation='missing'), 'admitted implementation'),
):
    try:
        choose_schedule(arms, common, capacity, start_hint=bad, **options)
    except ValueError as err:
        assert reason in str(err)
    else:
        raise AssertionError(f'invalid schedule hint: {bad!r}')
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_boundary_tiebreak_preserves_makespan_and_advances_shared_issue():
    code = r"""
from solver.control_dispatch.boundary import BoundaryArm, solve_region
from solver.control_dispatch.schedule import IssueGraph

ordinary = BoundaryArm("ordinary", ("before", "target"),
                       IssueGraph(((("flow", 1),), (("valu", 1),)), ((0, 1, 1),)), (0, 0), (1, 1), (0, 1))
packed = BoundaryArm("packed", ("before", "extra", "target"),
                     IssueGraph(((("flow", 1),), (("flow", 1),), (("valu", 1),)), ()), (0, 0, 0), (1, 1, 1), (0, 1, 0))
caps = {"flow": 1, "valu": 1}
for fixed, expected, chosen in (("ordinary", 1, "ordinary"), ("packed", 0, "packed"), (None, 0, "packed")):
    result, _ = solve_region((ordinary, packed), caps, horizon=4, budget=0.1, fixed=fixed, tie_issue="target")
    assert (result["status"], result["bound"], result["cycles"]) == ("OPTIMAL", 2, 2)
    assert (result["selected"], result["tie_tick"]) == (chosen, expected)
    assert result["weighted_objective"] == result["weighted_objective_bound"] == 10 + expected
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_clock_window_bound_counts_multi_unit_use_and_absolute_latest():
    from solver.control_dispatch.boundary import BoundaryArm
    from solver.control_dispatch.clock_windows import clock_window_bound

    arm = BoundaryArm(
        "original",
        ("tag", "anchored"),
        IssueGraph(((("valu", 2),), (("valu", 2),)), ((0, 1, -1),), ((1, 0),)),
        (0, 0),
        (1, 1),
        (1, 0),
    )
    proof = clock_window_bound(arm, {"valu": 3}, issue="tag", horizon=2)
    assert proof["initial_lower"] == 0 and proof["lower"] == 1
    assert proof["exclusions"][0]["overload"] == {
        "engine": "valu",
        "window": [0, 1],
        "demand": 4,
        "capacity": 3,
        "issues": [("tag", 2), ("anchored", 2)],
    }
    assert clock_window_bound(arm, {"valu": 3}, issue="tag", horizon=2, checks=0)["lower"] == 0


def test_clock_window_cutoff_uses_the_model_issue_domain():
    code = r"""
from solver.control_dispatch.boundary import BoundaryArm, solve_region
from solver.control_dispatch.schedule import IssueGraph

zero_tail = BoundaryArm(
    "zero", ("tag", "mobile"), IssueGraph(((("alu", 1),), (("alu", 1),)), ()),
    (0, 0), (0, 0), (0, 1),
)
negative_tail = BoundaryArm(
    "negative", ("tag", "first", "second"),
    IssueGraph(((("alu", 1),), (("alu", 1),), (("alu", 1),)), (), ((1, 0), (2, 1))),
    (0, 0, 1), (-1, 1, 0), (2, 0, 1),
)
for arm, horizon, expected_dates, expected_lower in (
    (zero_tail, 2, [0, 1], 0),
    (negative_tail, 3, [2, 0, 1], 2),
):
    for cutoff in (None, 1, horizon):
        result, dates = solve_region(
            (arm,), {"alu": 1}, horizon=horizon, budget=0.1, tie_issue="tag", clock_cutoff=cutoff
        )
        assert dates == expected_dates
        assert (result["status"], result["cycles"], result["tie_tick"]) == ("OPTIMAL", 1, dates[0])
        assert result["weighted_objective"] == horizon + 1 + dates[0]
        if cutoff is not None:
            proof = result["clock_window_proofs"][arm.name]
            assert proof["lower"] == expected_lower
            assert proof.get("model_horizon", cutoff) == horizon
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_clock_window_cut_ablation_keeps_longer_horizon_witness():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            'import runpy; runpy.run_path("docs/research/ssa-gather-fields/pack_clock_pressure.py", run_name="__main__")',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    receipt = json.loads(result.stdout)
    assert receipt["unpropagated"]["lower"] == 0
    proof = receipt["strengthened"]["original"]["clock_window_proofs"]["original"]
    assert proof["lower"] == 1
    assert [step["engine"] for step in proof["exclusions"][0]["propagation"]] == ["load", "flow"]
    assert receipt["strengthened"]["open"]["tie_tick"] == 0
    assert receipt["longer_horizon_scope_check"]["dates"] == [0, 1, 3, 2]
