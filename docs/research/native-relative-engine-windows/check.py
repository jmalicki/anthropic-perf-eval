"""Check unrestricted conditional row semantics by exhaustive enumeration."""

from itertools import product

from ortools.sat import cp_model_pb2 as pb

from audit import append_capacity


def holds(model, values):
    def lit(code):
        return values[code] if code >= 0 else not values[~code]

    for c in model.constraints:
        if not all(lit(g) for g in c.enforcement_literal):
            continue
        value = sum(values[i] * k for i, k in zip(c.linear.vars, c.linear.coeffs, strict=True))
        if not c.linear.domain[0] <= value <= c.linear.domain[-1]:
            return False
    return True


def check(floor):
    model = pb.CpModelProto()
    model.variables.add(name="makespan", domain=[floor, 9])
    model.variables.add(name="event_1", domain=[0, 1])
    model.variables.add(name="event_2", domain=[0, 1])
    model.variables.add(name="probe_mode", domain=[0, 1])
    model.objective.vars.append(0)
    model.objective.coeffs.append(1)
    # Original presence count is event_1 + (not event_2).
    append_capacity(model, "cumul_flow", 2, 3, 1, {1: 1, 2: -1}, condition=~3)
    assert len(model.variables) == (5 if floor < 4 else 4)
    for m, pos, neg, mode in product(range(floor, 10), range(2), range(2), range(2)):
        phase = int(m >= 4)
        values = [m, pos, neg, mode]
        if floor < 4:
            values.append(phase)
        assert holds(model, values) == (mode == 1 or pos + (1 - neg) <= max(0, m - 4))
        if floor < 4:
            assert not holds(model, [m, pos, neg, mode, 1 - phase])


if __name__ == "__main__":
    check(0)
    check(4)
