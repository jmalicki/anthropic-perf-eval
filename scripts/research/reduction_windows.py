"""Discover implied presence budgets in half-open windows of a CpModelProto.

For any unguarded cumulative, sum its capacity constraint over [a,b).
A present unit issue whose entire start domain lies there contributes its
demand once. Other intervals contribute nonnegative work and can be omitted.
Repeated guards add, and a negative guard denotes 1 - x. This uses the
actual interval clocks even when a lane can precede its op's issue clock.

Discovery samples windows. Replay needs only the cumulative index and the
two endpoints, and checks containment against the receiving model's domains.
The caller must validate the source proto and preserve any domain reductions
used here (including a target horizon, if one has been applied).
"""

from collections import Counter
from fractions import Fraction
from math import gcd

from packages.cpsat_lab.cpsat_lab.issue_bounds import _overload
from packages.cpsat_lab.cpsat_lab.window_cover import _is_constant, _unit_start

# Independent of the number of ticks in the horizon.
_ENDPOINTS = 12
_ROWS_PER_RESOURCE = 4


def _jobs(proto, index):
    """Yield a resource's checked (release, exclusive deadline, presence, demand) records."""
    row = proto.constraints[index]
    if not row.HasField("cumulative") or row.enforcement_literal:
        return
    resource = row.cumulative
    if not _is_constant(resource.capacity) or resource.capacity.offset < 0:
        return
    if len(resource.intervals) != len(resource.demands):
        return
    if any(not _is_constant(d) or d.offset < 0 for d in resource.demands):
        return
    seen = set()
    for member, demand in zip(resource.intervals, resource.demands, strict=True):
        if member in seen or not demand.offset or not 0 <= member < len(proto.constraints):
            continue
        seen.add(member)
        try:
            start, guards = _unit_start(proto, member)
        except ValueError:
            # Includes non-unit intervals such as a variable makespan tail.
            continue
        lo = hi = start.offset
        if start.vars:
            v = start.vars[0]
            if not 0 <= v < len(proto.variables):
                continue
            domain = proto.variables[v].domain
            a, b = domain[0] * start.coeffs[0], domain[-1] * start.coeffs[0]
            lo += min(a, b)
            hi += max(a, b)
        literal = None
        if guards:
            (literal,) = guards
            var = max(literal, ~literal)
            if var >= len(proto.variables):
                continue
            domain = proto.variables[var].domain
            if domain[0] < 0 or domain[-1] > 1:
                continue
            if domain[0] == domain[-1]:
                if domain[0] != int(literal >= 0):
                    continue
                literal = None
        yield lo, hi + 1, literal, demand.offset


def _normalize(coefficients, upper):
    """Canonicalize an integer upper side on Booleans. Ignore tautologies."""
    maximum = sum(c for c in coefficients.values() if c > 0)
    if maximum <= upper:
        return None
    if upper < sum(c for c in coefficients.values() if c < 0):
        return (), -1
    divisor = gcd(*coefficients.values())
    terms = tuple(sorted((i, c // divisor) for i, c in coefficients.items() if c))
    if sum(abs(c) for _, c in terms) >= 1 << 62:
        return None  # Avoid CP-SAT activity overflow on unusually large demands.
    return terms, upper // divisor


def _row(jobs, capacity, start, end):
    coefficients = Counter()
    upper = capacity * (end - start)
    for release, deadline, lit, demand in jobs:
        if start <= release and deadline <= end:
            if lit is None:
                upper -= demand
            elif lit >= 0:
                coefficients[lit] += demand
            else:
                upper -= demand
                coefficients[~lit] -= demand
    return _normalize(coefficients, upper)


def derive(proto, cumulative_index, start, end):
    """Return (coefficients, upper) for sum(c[i]*x[i]) <= upper, or None.

    A contradiction is ({}, -1). The row is independent of discovery scores.
    No optional issue contributes solely because its hint falls in the window.
    """
    if any(type(i) is not int for i in (cumulative_index, start, end)):
        return None
    if not 0 <= cumulative_index < len(proto.constraints) or not -(1 << 63) <= start < end < 1 << 63:
        return None
    jobs = list(_jobs(proto, cumulative_index))
    if not jobs:
        # Unsupported affine capacity may have a negative constant offset.
        # Never interpret that offset alone as a capacity.
        return None
    cap = proto.constraints[cumulative_index].cumulative.capacity.offset
    row = _row(jobs, cap, start, end)
    return (dict(row[0]), row[1]) if row else None


def _sample(values):
    dates = sorted(set(values))
    if len(dates) <= _ENDPOINTS:
        return dates
    return [dates[i * (len(dates) - 1) // (_ENDPOINTS - 1)] for i in range(_ENDPOINTS)]


def _source_sides(proto, guards):
    """Direct linear sides after folding fixed terms and relaxing other clocks to their box."""
    for constraint in proto.constraints:
        if not constraint.HasField("linear") or constraint.enforcement_literal:
            continue
        expr = constraint.linear
        if not expr.domain or any(i < 0 for i in expr.vars) or not any(i in guards for i in expr.vars):
            continue
        for sign, bound in ((1, expr.domain[-1]), (-1, -expr.domain[0])):
            if bound >= (1 << 63) - 1:
                continue
            costs = Counter()
            projected = False
            for i, coeff in zip(expr.vars, expr.coeffs, strict=True):
                c = sign * coeff
                if i in guards:
                    costs[i] += c
                else:
                    d = proto.variables[i].domain
                    projected |= d[0] != d[-1]
                    bound -= c * (d[0] if c >= 0 else d[-1])
            if costs and (row := _normalize(costs, bound)):
                yield row, projected


def _rank(row):
    # Prefer rows with the smallest fraction of optional work left available.
    terms, upper = row
    minimum = sum(c for _, c in terms if c < 0)
    width = sum(abs(c) for _, c in terms)
    return Fraction(upper - minimum, width or 1), len(terms)


def _implied(row, retained):
    """For a·x<=b and retained c·x<=d, check d + max_box((a-c)·x) <= b."""
    terms, upper = row
    for coefficients, bound in retained:
        # Start with max_box(-c·x), then adjust coordinates used by a.
        excess = bound - upper - sum(min(c, 0) for c in coefficients.values())
        for i, a in terms:
            c = coefficients.get(i, 0)
            excess += max(a - c, 0) + min(c, 0)
        if excess <= 0:
            return True
    return False


def census(proto):
    """Return retained (resource, start, end) triples and a reproducible funnel.

    Each supported cumulative contributes at most 12 x 12 endpoint pairs
    plus one earliest-deadline overload witness for mandatory unit demands.
    If all jobs (even incompatible alternatives) fit as independent units
    on the hulls, no contained-domain window of this resource can cut a bit
    assignment. This last check covers unsampled endpoints as well.
    Nontrivial means some assignment of the free guard bits violates the row.
    Distinct counts normalized rows, nonduplicate excludes direct linear copies.
    Dominated counts additional rows proved by a stronger same-normal source
    side (including box projection) or a previously retained row of this engine.
    The screen is sufficient only. Remaining rows beyond the cap are untested
    as solver improvements. No search or solver presolve runs here.
    """
    rows = {}
    scanned = resources = issues = nontrivial = 0
    extra = all_fit = 0
    for index, constraint in enumerate(proto.constraints):
        if not constraint.HasField("cumulative"):
            continue
        jobs = list(_jobs(proto, index))
        if not jobs:
            continue
        resources += 1
        issues += len(jobs)
        cap = constraint.cumulative.capacity.offset
        releases = _sample(j[0] for j in jobs)
        deadlines = _sample(j[1] for j in jobs)
        grid = [(a, b) for a in releases for b in deadlines if a < b]
        units = [(a, b - 1, i) for i, (a, b, _, d) in enumerate(jobs) if d == 1]
        mandatory = [job for job in units if jobs[job[2]][2] is None]
        conflict = _overload(mandatory, cap)
        if conflict is not None:
            a, last, _ = conflict
            if (a, last + 1) not in grid:
                grid.append((a, last + 1))
                extra += 1
        elif len(units) == len(jobs) and _overload(units, cap) is None:
            all_fit += 1
        for start, end in grid:
            scanned += 1
            if row := _row(jobs, cap, start, end):
                nontrivial += 1
                rows.setdefault(row, (index, start, end))

    normals = {terms for terms, _ in rows}
    guards = {v for terms in normals for v, _ in terms}
    duplicates = set()
    strongest = {}
    if guards:
        for row, projected in _source_sides(proto, guards):
            if not projected and row in rows:
                duplicates.add(row)
            terms, bound = row
            if terms in normals:
                strongest[terms] = min(strongest.get(terms, bound), bound)

    windows = []
    retained = {}
    dominated = skipped = 0
    for row in sorted(rows, key=_rank):
        if row in duplicates:
            continue
        index, start, end = rows[row]
        previous = retained.setdefault(index, [])
        terms, upper = row
        if strongest.get(terms, upper + 1) <= upper or _implied(row, previous):
            dominated += 1
        elif len(previous) >= _ROWS_PER_RESOURCE:
            skipped += 1
        else:
            previous.append((dict(terms), upper))
            windows.append((index, start, end))
    return windows, {
        "resources": resources,
        "issues": issues,
        "extra_overloads": extra,
        "all_fit": all_fit,
        "scanned": scanned,
        "nontrivial": nontrivial,
        "distinct": len(rows),
        "nonduplicate": len(rows) - len(duplicates),
        "dominated": dominated,
        "skipped": skipped,
        "retained": len(windows),
    }


def discover(proto):
    """Yield the census shortlist in deterministic order."""
    yield from census(proto)[0]
