from itertools import product

from ortools.sat import cp_model_pb2

from scripts.research.factor_static_work import factor_static_work


def test_factor_preserves_all_assignments_and_hints():
    model = cp_model_pb2.CpModelProto()
    for name in ("a", "b", "c", "d", "gate"):
        model.variables.add(name=name, domain=[0, 1])
    for i, (weight, lower, upper) in enumerate([(1, 1, 3), (-3, -9, -3), (2, 0, 4)]):
        c = model.constraints.add(name=f"makespan_rows_alu_tail_{i}")
        c.linear.vars.extend(range(4))
        c.linear.coeffs.extend([weight] * 4)
        c.linear.domain.extend([lower, upper])
        if i == 0:
            c.enforcement_literal.append(4)
    model.solution_hint.vars.extend(range(5))
    model.solution_hint.values.extend([1, 1, 0, 0, 1])
    original = cp_model_pb2.CpModelProto.FromString(model.SerializeToString())

    def holds(row, values):
        if any(not values[g] for g in row.enforcement_literal):
            return True
        score = sum(values[v] * c for v, c in zip(row.linear.vars, row.linear.coeffs, strict=True))
        return row.linear.domain[0] <= score <= row.linear.domain[1]

    report = factor_static_work(model)
    assert report == {"auxiliary_sums": 1, "factored_variables": 4, "rewritten_rows": 3, "nonzeros_saved": 4}
    assert list(model.solution_hint.values) == [1, 1, 0, 0, 1, 2]
    for bits in product((0, 1), repeat=5):
        expected = all(holds(row, bits) for row in original.constraints)
        extensions = [count for count in range(5) if all(holds(row, (*bits, count)) for row in model.constraints)]
        assert extensions == ([sum(bits[:4])] if expected else [])

    del original.solution_hint.vars[-2:]
    del original.solution_hint.values[-2:]
    factor_static_work(original)
    assert list(original.solution_hint.vars) == [0, 1, 2]
