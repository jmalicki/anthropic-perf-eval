"""Choose and verify a two-digit product-address geometry for two packet bands."""

import json
from itertools import combinations, pairwise, product


def rows(pitch):
    """One parent uses three contiguous words; four children use seven each.

    Sort children in logical key order so an affine correction can keep the
    downstream canonical address. The first-level VLOAD may choose any field
    offsets. The introduced predicate is signed lo-hi (truthy for unequal).
    """
    for starts in combinations(range(pitch - 6), 4):
        if any(b - a < 7 for a, b in pairwise(starts)):
            continue
        occupied = {u for p in starts for u in range(p, p + 7)}
        free = set(range(pitch)) - occupied
        for anchor in range(pitch - 7):
            fields = [n - anchor for n in sorted(free) if anchor <= n < anchor + 8]
            if len(fields) < 3:
                continue
            a, b, c, d = (v - anchor for v in starts)
            if a != -d or b != -c or not a < b < 0:
                continue
            if any(8 * j != p + (j % 2 - j // 2) for j, p in enumerate(starts)):
                continue
            yield (pitch, anchor, tuple(fields[:3]), starts, -a, -b)


def verify(row):
    pitch, anchor, fields, starts, equal, unequal = row
    role_map = {}
    for tree_start in (7, 8):
        indices = tree_start + 2047
        for k, h, l, u, v, w in product(
            range(8), range(2), range(2), range(2), range(2), range(2)
        ):
            p = indices + pitch * k + anchor
            correction = l - h
            address = p + (1 if h else -1) * (unequal if correction else equal)
            assert address == indices + pitch * k + starts[2 * h + l]
            actual = (
                address + correction + tree_start - indices + 255 + 4 * u + 2 * v + w
            )
            reference = tree_start + 255 + 32 * k + 8 * (2 * h + l) + 4 * u + 2 * v + w
            assert actual == reference
            for role, field in enumerate(fields):
                key = 32 * k + anchor + field
                ident = (3, k, role)
                assert role_map.setdefault(key, ident) == ident
            for role in range(7):
                key = address - indices + role
                ident = (5, 4 * k + 2 * h + l, role)
                assert role_map.setdefault(key, ident) == ident
            assert max(address, p) + 7 < indices + 256
    assert len(role_map) == 248
    return sorted(set(range(256)) - set(role_map))


def select_row():
    from ortools.sat.python import cp_model

    # The downstream 32-word canonical contribution fixes the block pitch.
    # Conditional on the one-FMA depth-5 target, minimize occupied read span.
    options = list(rows(32))
    model = cp_model.CpModel()
    choices = [model.new_bool_var(f"row{i}") for i in range(len(options))]
    model.add_exactly_one(choices)
    model.minimize(
        sum(
            choice * (8 + max(row[1], *row[3])) for row, choice in zip(options, choices)
        )
    )
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    if solver.solve(model) != cp_model.OPTIMAL:
        raise ValueError("geometry unavailable")
    return next(
        row for row, literal in zip(options, choices) if solver.boolean_value(literal)
    )


if __name__ == "__main__":
    choice = select_row()
    print(json.dumps({"row": choice, "padding": verify(choice)}))
