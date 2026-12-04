"""Check exact sorted lane projection including either guard value."""

from itertools import combinations_with_replacement, product

from ortools.sat import cp_model_pb2 as pb

from scripts.research.lane_row_compression import add_lane_orders, exact_rows, implied_rows, remove_rows


def test_sorted_lane_projection_exhaustive():
    model = pb.CpModelProto()
    for i in range(8):
        model.variables.add(name=f"alu_c0_{i}", domain=[0, 2])
    model.variables.add(name="pred", domain=[0, 1])
    model.variables.add(name="producer", domain=[0, 2])
    model.variables.add(name="completion", domain=[0, 2])
    model.variables.add(name="scratch_start", domain=[0, 2])

    def row(name, x, y, guard=(), lag=0):
        ct = model.constraints.add(name=name, enforcement_literal=guard)
        ct.linear.vars.extend([x, y])
        ct.linear.coeffs.extend([1, -1])
        ct.linear.domain.extend([lag, 2**63 - 1])

    for i in range(8):
        row(f"shift_alu_prec_0_{i}_dep_1_off", i, 9, [-9])
        row(f"completion_ge_alu_0_{i}", 10, i)
        row(f"scratch_shifted_start_ge_alu_0_{i}", i, 11)
    row("shift_alu_prec_0_7_dep_1_off", 7, 9, [8], 1)
    row("shift_alu_prec_0_7_dep_1_on", 7, 9, [-9], 1)

    def holds(rows, v):
        return all(
            not all(v[g] if g >= 0 else not v[-g - 1] for g in guards)
            or dom[0] <= sum(v[j] * k for j, k in terms) <= dom[-1]
            for _, _, (guards, dom, terms) in rows
        )

    add_lane_orders(model)
    original = list(exact_rows(model))
    drop = implied_rows(model)
    assert len(drop) == 21
    remove_rows(model, drop)
    compressed = list(exact_rows(model))
    for issues in combinations_with_replacement(range(3), 8):
        for pred, producer, completion, scratch in product(range(2), range(3), range(3), range(3)):
            values = (*issues, pred, producer, completion, scratch)
            assert holds(original, values) == holds(compressed, values)


def test_holey_linear_domain_is_not_monotone():
    model = pb.CpModelProto()
    for i in range(8):
        model.variables.add(name=f"alu_c0_{i}", domain=[0, 1])
    producer = len(model.variables)
    model.variables.add(name="producer", domain=[0, 0])
    for i in range(8):
        row = model.constraints.add(name=f"shift_alu_prec_0_{i}_dep_1_valu").linear
        row.vars.extend([i, producer])
        row.coeffs.extend([1, -1])
        row.domain.extend([0, 0, 2, 2**63 - 1])
    add_lane_orders(model)
    drops = implied_rows(model)
    assert not drops
    values = [0, 1, 1, 1, 1, 1, 1, 1, 0]
    assert all(values[i] <= values[i + 1] for i in range(7))
    assert values[0] - values[producer] == 0  # retained extreme row holds
    assert values[1] - values[producer] == 1  # second row falls in the hole
