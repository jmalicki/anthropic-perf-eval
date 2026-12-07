"""Factor common producer bounds on all eight clocks of a shiftable consumer."""

from __future__ import annotations

from collections import defaultdict
import re

from scripts.research.share_lane_readiness import _compact_rows, _INT64_MAX, _ROW_KINDS

_LANE = re.compile(r"alu_c(\d+)_([0-7])")


def share_consumer_minima(model):
    """In each complete eight-lane group, min(lanes) >= t iff all lanes >= t."""
    groups = defaultdict(list)
    if model.HasField("symmetry") or any(r.WhichOneof("constraint") not in _ROW_KINDS for r in model.constraints):
        raise ValueError("unsupported model feature for row compaction")
    for i, row in enumerate(model.constraints):
        if not row.name.startswith("shift_alu_prec_") or not row.name.endswith(("_valu", "_off")):
            continue
        expr = row.linear
        if (
            not row.HasField("linear")
            or len(expr.vars) != 2
            or list(expr.coeffs) != [1, -1]
            or list(expr.domain) != [1, _INT64_MAX]
        ):
            continue
        dest, source = expr.vars
        if min(dest, source) < 0 or max(dest, source) >= len(model.variables):
            raise ValueError("invalid lane precedence variable")
        lane = _LANE.fullmatch(model.variables[dest].name)
        if lane:
            key = (lane[1], source, tuple(row.enforcement_literal))
            groups[key].append((int(lane[2]), dest, i))

    by_lanes = defaultdict(list)
    for members in groups.values():
        ordered = sorted(members)
        if [lane for lane, _, _ in ordered] == list(range(8)):
            by_lanes[tuple(dest for _, dest, _ in ordered)].append([index for _, _, index in ordered])

    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    removed = set()
    count = 0
    for lanes, constraints in by_lanes.items():
        minimum = len(model.variables)
        start_name = model.variables[lanes[0]].name
        domains = [model.variables[i].domain for i in lanes]
        model.variables.add(
            name=f"first_{start_name}",
            domain=[min(d[0] for d in domains), min(d[-1] for d in domains)],
        )
        # OR-Tools expresses a minimum as -m = max(-lane_0, ..., -lane_7).
        definition = model.constraints.add(name=f"first_min_{start_name}").lin_max
        definition.target.vars.append(minimum)
        definition.target.coeffs.append(-1)
        for i in lanes:
            definition.exprs.add(vars=[i], coeffs=[-1])
        if all(i in hint for i in lanes):
            model.solution_hint.vars.append(minimum)
            model.solution_hint.values.append(min(hint[i] for i in lanes))
        for indices in constraints:
            model.constraints[indices[0]].linear.vars[0] = minimum
            removed.update(indices[1:])
            count += 1
    if removed:
        _compact_rows(model, removed)
    return dict(minima=len(by_lanes), producer_bounds=count, rows_saved=len(removed) - len(by_lanes))
