"""Expose implied two-clock bounds from native select-mode precedences."""

from ortools.sat import cp_model_pb2


def add_mode_precedences(proto: cp_model_pb2.CpModelProto):
    """Append weaker and mode-conditional rows without restricting the source model."""
    counts = {"source_unguarded": 0, "source_guarded": 0, "added": 0}
    for constraint in list(proto.constraints):
        if not constraint.HasField("linear"):
            continue
        row = constraint.linear
        if len(row.vars) != 3 or sorted(row.coeffs) != [-1, -1, 1] or row.domain[0] <= -(1 << 50):
            continue
        terms = dict(zip(row.vars, row.coeffs, strict=True))
        if len(terms) != 3:
            continue
        modes = [
            i
            for i, k in terms.items()
            if k == -1
            and proto.variables[i].name.startswith(("select_fma_extra_", "select_choice_"))
            and list(proto.variables[i].domain) == [0, 1]
        ]
        if len(modes) != 1:
            continue
        mode = modes[0]
        source = next(i for i, k in terms.items() if k == -1 and i != mode)
        dest = next(i for i, k in terms.items() if k == 1)
        guards = list(constraint.enforcement_literal)
        counts["source_guarded" if guards else "source_unguarded"] += 1
        for value in (0, 1):
            target = proto.constraints.add(
                name=f"implied_{constraint.name}_{value}", enforcement_literal=guards + ([mode] if value else [])
            ).linear
            target.vars.extend([dest, source])
            target.coeffs.extend([1, -1])
            target.domain.extend([row.domain[0] + value, (1 << 63) - 1])
            counts["added"] += 1
    return counts
