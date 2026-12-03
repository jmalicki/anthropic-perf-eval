from ortools.sat import cp_model_pb2
import pytest

from scripts.research.issue_order_repair import issue_order_neighborhood
from scripts.research.temporal_domain_closure import temporal_bounds


def _calendar():
    # A noncritical operation gets the FLOW slot before the chain's producer.
    # Reversing these two issues lets its consumer finish one cycle earlier.
    m = cp_model_pb2.CpModelProto()
    for name in ("short", "producer", "consumer", "makespan", "enabled"):
        m.variables.add(name=name, domain=[1, 3] if name == "makespan" else [0, 1] if name == "enabled" else [0, 2])
    for v in (0, 1):
        r = m.constraints.add(name=f"issue{v}")
        r.enforcement_literal.append(4)
        it = r.interval
        it.start.vars.append(v)
        it.start.coeffs.append(1)
        it.size.offset = 1
        it.end.CopyFrom(it.start)
        it.end.offset = 1
    engine = m.constraints.add(name="cumul_flow").cumulative
    engine.intervals.extend([0, 1])
    engine.capacity.offset = 1
    for _ in range(2):
        engine.demands.add(offset=1)
    for i, j in ((1, 2), (0, 3), (1, 3), (2, 3)):
        r = m.constraints.add().linear
        r.vars.extend([i, j])
        r.coeffs.extend([-1, 1])
        r.domain.extend([1, 2**63 - 1])
    m.objective.vars.append(3)
    m.objective.coeffs.append(1)
    m.objective.scaling_factor = 1
    m.solution_hint.vars.extend(range(5))
    m.solution_hint.values.extend([0, 1, 2, 3, 1])
    return m


def test_minimum_cut_restores_critical_exchange_and_preserves_capacity():
    original = _calendar()
    ordered = cp_model_pb2.CpModelProto.FromString(original.SerializeToString())
    issue_order_neighborhood(ordered)
    assert temporal_bounds(ordered)[0][3] == 3
    released = cp_model_pb2.CpModelProto.FromString(original.SerializeToString())
    result = issue_order_neighborhood(released, release_for=2, minimum_cut=True)
    assert result["released"] == 1
    assert temporal_bounds(released)[0][3] == 2
    assert list(released.variables[4].domain) == [1, 1]
    assert released.constraints[2] == original.constraints[2]
    from ortools.sat.python import cp_model
    from scripts.research.cpsat_proto_ops import to_solver_model

    for model, optimum in ((ordered, 3), (released, 2)):
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = 0.1
        assert solver.solve(to_solver_model(model)) == cp_model.OPTIMAL
        assert solver.objective_value == optimum


def test_weighted_scratch_tracks_keep_live_ranges_disjoint():
    m = _calendar()
    # Both scratch intervals may change duration, and the second needs both
    # available words. Their original adjacent lifetimes must stay ordered.
    m.variables.add(name="length", domain=[1, 2])
    m.variables.add(name="next_start", domain=[0, 2])
    m.solution_hint.vars.extend([5, 6])
    m.solution_hint.values.extend([1, 1])
    refs = []
    for start, end in ((0, 1), (6, 2)):
        refs.append(len(m.constraints))
        it = m.constraints.add().interval
        for expr, v in ((it.start, start), (it.end, end), (it.size, 5)):
            expr.vars.append(v)
            expr.coeffs.append(1)
    resource = m.constraints.add(name="cumul_scratch").cumulative
    resource.intervals.extend(refs)
    resource.capacity.offset = 2
    resource.demands.add(offset=1)
    resource.demands.add(offset=2)
    stats = issue_order_neighborhood(m, scratch_tracks=True)
    assert stats["engines"]["cumul_scratch"]["precedences"] == 1
    last = m.constraints[-1].linear
    assert list(zip(last.vars, last.coeffs, strict=True)) == [(1, -1), (6, 1)]
    assert last.domain[0] == 0


def test_mandatory_path_cannot_be_cut():
    model = _calendar()
    row = model.constraints.add(name="required source order").linear
    row.vars.extend([0, 1])
    row.coeffs.extend([-1, 1])
    row.domain.extend([1, 2**63 - 1])
    with pytest.raises(ValueError, match="mandatory path"):
        issue_order_neighborhood(model, release_for=2, minimum_cut=True)


def test_scratch_tracks_require_a_supported_aggregate():
    with pytest.raises(ValueError, match="aggregate cumul_scratch"):
        issue_order_neighborhood(_calendar(), scratch_tracks=True)
