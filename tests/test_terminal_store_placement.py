"""Exhaustive small checks for the endpoint placement projection."""

from collections import Counter
from itertools import product

from ortools.sat import cp_model_pb2 as pb

from scripts.research.cpsat_endpoint_certificate import TerminalChain
from scripts.research.terminal_store_placement import add_terminal_placement, prioritize_placement


def _placement():
    model = pb.CpModelProto()
    for i in range(9):
        model.variables.add(name=f"v{i}", domain=[0, 6])
    chains = (TerminalChain(2, 1, (3, 4)), TerminalChain(6, 5, (7, 8)))
    proof = {"interior_capacity": 16, "startup_cycle_cap": 16, "mandatory_work": 48}
    model.solution_hint.vars.extend(range(9))
    model.solution_hint.values.extend((6, 4, 2, 1, 1, 5, 4, 3, 3))
    latest, suffix = add_terminal_placement(model, 0, chains, 1, proof)
    return model, chains, latest, suffix


def _satisfies(model, values):
    def lit(i):
        return values[i] if i >= 0 else not values[-i - 1]

    for row in model.constraints:
        if not all(map(lit, row.enforcement_literal)):
            continue
        if row.HasField("bool_or"):
            if not any(map(lit, row.bool_or.literals)):
                return False
        else:
            value = sum(values[i] * c for i, c in zip(row.linear.vars, row.linear.coeffs, strict=True))
            lo, hi = row.linear.domain
            if value < lo or value > hi:
                return False
    return True


def test_every_feasible_terminal_assignment_has_one_extension():
    model, chains, latest, suffix = _placement()
    feasible = 0
    for horizon in (5, 6):
        placements = [
            (store, child, a, b)
            for store in range(3, horizon)
            for child in range(2, store)
            for a, b in product(range(1, child), repeat=2)
        ]
        for left, right in product(placements, repeat=2):
            if left[0] == right[0] or max(Counter(left[1:] + right[1:]).values()) > 2:
                continue
            feasible += 1
            original = (horizon, *left, *right)
            expected = tuple(int(original[chain.store] >= horizon - offset) for chain in chains for offset in (1, 2))
            assert [bits for bits in product((0, 1), repeat=4) if _satisfies(model, original + bits)] == [expected]
    assert feasible > 0
    assert list(model.solution_hint.vars) == list(range(13))
    assert list(model.solution_hint.values)[9:] == [0, 1, 1, 1]
    assert latest == [9, 11]
    assert suffix == [10, 12]


def test_decision_order_changes_only_the_search_strategy():
    model, _, latest, suffix = _placement()
    previous = model.search_strategy.add()
    previous.exprs.add(vars=[0], coeffs=[1])
    old_strategy = previous.SerializeToString()
    original_rows = [row.SerializeToString() for row in model.constraints]
    prioritize_placement(model, latest, suffix)
    assert [row.SerializeToString() for row in model.constraints] == original_rows
    assert model.search_strategy[2].SerializeToString() == old_strategy
    for group, decision in zip((latest, suffix), model.search_strategy[:2], strict=True):
        assert decision.variable_selection_strategy == pb.DecisionStrategyProto.CHOOSE_FIRST
        assert decision.domain_reduction_strategy == pb.DecisionStrategyProto.SELECT_MAX_VALUE
        assert [expr.vars[0] for expr in decision.exprs] == group
