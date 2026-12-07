"""Exact AllDifferent projection for an exported integer unit-capacity FLOW resource."""

from dataclasses import dataclass

# Leave arithmetic headroom for the independent terms of both channel rows.
_LIMIT = 2**61 - 1


@dataclass(frozen=True)
class Clock:
    index: int | None
    coeff: int
    offset: int

    def hull(self, variables):
        if self.index is None:
            return self.offset, self.offset
        domain = variables[self.index].domain
        if not domain:
            raise ValueError("empty FLOW clock domain")
        products = self.coeff * domain[0], self.coeff * domain[-1]
        lo, hi = min(products) + self.offset, max(products) + self.offset
        if max(map(abs, (*products, lo, hi, self.offset))) > _LIMIT:
            raise ValueError("FLOW affine clock exceeds supported integer range")
        return lo, hi

    def hinted_value(self, hint):
        if self.index is None:
            return self.offset
        if self.index in hint:
            return self.offset + self.coeff * hint[self.index]

    def set_expr(self, expr):
        expr.offset = self.offset
        if self.index is not None:
            expr.vars.append(self.index)
            expr.coeffs.append(self.coeff)


def _clock(expr, n):
    if not expr.vars and not expr.coeffs:
        if abs(expr.offset) > _LIMIT:
            raise ValueError("FLOW clock offset exceeds supported integer range")
        return Clock(None, 0, expr.offset)
    if len(expr.vars) != 1 or len(expr.coeffs) != 1 or not 0 <= expr.vars[0] < n or not expr.coeffs[0]:
        raise ValueError("FLOW interval must use a constant or single-variable affine clock")
    return Clock(expr.vars[0], expr.coeffs[0], expr.offset)


def _equality(model, name, terms, value, guard):
    row = model.constraints.add(name=name, enforcement_literal=[guard]).linear
    row.vars.extend(i for i, _ in terms)
    row.coeffs.extend(c for _, c in terms)
    row.domain.extend([value, value])


def rewrite_flow(source, *, replace=False):
    """Copy the model and append an exact FLOW projection.

    In replacement mode, clear the original FLOW capacity payload and equivalent
    unguarded NoOverlap payloads in place, keeping every interval index.
    """
    resource = [i for i, row in enumerate(source.constraints) if row.name == "cumul_flow"]
    if len(resource) != 1:
        raise ValueError("expected a unique cumul_flow row")
    resource_index = resource[0]
    row = source.constraints[resource_index]
    nvars = len(source.variables)
    unit = Clock(None, 0, 1)
    if row.enforcement_literal or not row.HasField("cumulative") or _clock(row.cumulative.capacity, nvars) != unit:
        raise ValueError("FLOW must be an unguarded unit-capacity cumulative")
    ids = list(row.cumulative.intervals)
    if len(set(ids)) != len(ids) or any(not 0 <= index < len(source.constraints) for index in ids):
        raise ValueError("FLOW interval indices must be valid and distinct")
    events = []
    for index, demand in zip(ids, row.cumulative.demands, strict=True):
        interval = source.constraints[index]
        if not interval.HasField("interval") or len(interval.enforcement_literal) > 1:
            raise ValueError("FLOW event must be an interval with at most one presence literal")
        if _clock(demand, nvars) != unit or _clock(interval.interval.size, nvars) != unit:
            raise ValueError("FLOW interval requires unit demand and size")
        clock = _clock(interval.interval.start, nvars)
        if _clock(interval.interval.end, nvars) != Clock(clock.index, clock.coeff, clock.offset + 1):
            raise ValueError("FLOW interval end must equal start plus one")
        presence = interval.enforcement_literal[0] if interval.enforcement_literal else None
        if presence is not None:
            index_of_guard = presence if presence >= 0 else ~presence
            if (
                not 0 <= index_of_guard < nvars
                or not source.variables[index_of_guard].domain
                or any(endpoint not in (0, 1) for endpoint in source.variables[index_of_guard].domain)
            ):
                raise ValueError("FLOW presence must refer to an original Boolean")
        events.append((index, clock, presence, clock.hull(source.variables)))

    id_set = set(ids)
    duplicates = [
        i
        for i, other in enumerate(source.constraints)
        if other.HasField("no_overlap")
        and not other.enforcement_literal
        and len(other.no_overlap.intervals) == len(ids)
        and set(other.no_overlap.intervals) == id_set
    ]
    optionals = sum(presence is not None for _, _, presence, _ in events)
    envelope = [
        min((lo for _, _, _, (lo, _) in events), default=0),
        max((hi for _, _, _, (_, hi) in events), default=0),
    ]
    if envelope[0] - optionals >= -_LIMIT:
        sentinel, step = envelope[0] - 1, -1
    elif envelope[1] + optionals <= _LIMIT:
        sentinel, step = envelope[1] + 1, 1
    else:
        raise ValueError("FLOW clock envelope has no room for distinct sentinels")

    model = type(source)()
    model.CopyFrom(source)
    if replace:
        for index in [resource_index, *duplicates]:
            original = model.constraints[index]
            original.ClearField("cumulative" if index == resource_index else "no_overlap")
            original.bool_and.SetInParent()

    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    all_diff = model.constraints.add(name="unit_flow_all_different").all_diff
    all_diff.SetInParent()
    for index, clock, presence, (lo, hi) in events:
        if presence is None:
            clock.set_expr(all_diff.exprs.add())
            continue
        z = len(model.variables)
        if sentinel < lo:
            domain = [sentinel, hi] if sentinel + 1 == lo else [sentinel, sentinel, lo, hi]
        else:
            domain = [lo, sentinel] if hi + 1 == sentinel else [lo, hi, sentinel, sentinel]
        model.variables.add(name=f"flow_projected_start_{index}", domain=domain)
        terms = [(z, 1)]
        if clock.index is not None:
            terms.append((clock.index, -clock.coeff))
        _equality(model, "flow_present_start", terms, clock.offset, presence)
        _equality(model, "flow_absent_sentinel", [(z, 1)], sentinel, ~presence)
        Clock(z, 1, 0).set_expr(all_diff.exprs.add())

        guard_index = presence if presence >= 0 else ~presence
        if guard_index in hint:
            is_present = hint[guard_index] == int(presence >= 0)
            hinted = clock.hinted_value(hint) if is_present else sentinel
            if hinted is not None:
                model.solution_hint.vars.append(z)
                model.solution_hint.values.append(hinted)
        sentinel += step

    return model, {
        "resource_index": resource_index,
        "duplicate_no_overlap_indices": duplicates,
        "events": len(events),
        "optional_events": optionals,
        "clock_envelope": envelope,
        "active_value_hull_volume": sum(hi - lo + 1 for _, _, _, (lo, hi) in events),
        "added_variables": optionals,
        "appended_constraints": len(model.constraints) - len(source.constraints),
        "neutralized_constraints": 1 + len(duplicates) if replace else 0,
    }
