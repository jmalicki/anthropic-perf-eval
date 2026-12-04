"""Add redundant coarse resource buckets to a native CP-SAT scheduling proto.

Every supported unit interval is assigned to exactly one bucket when present.
Original cumulatives and all choices remain in the model. Unsupported cumulatives
are left untouched, including variable-duration scratch intervals.
"""

from collections import defaultdict
from ortools.sat import cp_model_pb2


def add_buckets(p: cp_model_pb2.CpModelProto, width: int, stop: int) -> dict:
    if width <= 0 or stop <= 0:
        raise ValueError("width and stop must be positive")
    rows = selectors = skipped = 0
    for cumulative in list(p.constraints):
        if not cumulative.HasField("cumulative"):
            continue
        c = cumulative.cumulative
        if cumulative.enforcement_literal or c.capacity.vars or c.capacity.offset <= 0:
            skipped += 1
            continue
        supported = []
        for idx, demand in zip(c.intervals, c.demands, strict=True):
            iv = p.constraints[idx]
            start, size = iv.interval.start, iv.interval.size
            if (
                len(start.vars) != 1
                or list(start.coeffs) != [1]
                or start.offset
                or size.vars
                or size.offset != 1
                or demand.vars
                or demand.offset <= 0
                or len(iv.enforcement_literal) > 1
            ):
                break
            var = start.vars[0]
            domain = p.variables[var].domain
            if len(domain) < 2 or domain[0] < 0:
                break
            supported.append((var, domain[0], domain[-1], tuple(iv.enforcement_literal), demand.offset))
        else:
            buckets = defaultdict(list)
            for var, lo, hi, guard, demand in supported:
                choices = []
                # Include an overflow bucket so no source assignment is excluded.
                ranges = [(a, min(a + width - 1, stop - 1)) for a in range(0, stop, width)]
                ranges.append((stop, hi))
                for begin, end in ranges:
                    left, right = max(begin, lo), min(end, hi)
                    if left > right:
                        continue
                    b = len(p.variables)
                    p.variables.add(name=f"bucket_{selectors}", domain=[0, 1])
                    selectors += 1
                    choices.append(b)
                    row = p.constraints.add(enforcement_literal=[b]).linear
                    row.vars.append(var)
                    row.coeffs.append(1)
                    row.domain.extend([left, right])
                    if begin < stop:
                        buckets[begin].append((b, demand))
                row = p.constraints.add().linear
                row.vars.extend(choices)
                row.coeffs.extend([1] * len(choices))
                if guard:
                    lit = guard[0]
                    row.vars.append(lit if lit >= 0 else ~lit)
                    row.coeffs.append(-1 if lit >= 0 else 1)
                    value = 0 if lit >= 0 else 1
                else:
                    value = 1
                row.domain.extend([value, value])
            for begin, terms in sorted(buckets.items()):
                row = p.constraints.add().linear
                row.vars.extend(v for v, _ in terms)
                row.coeffs.extend(d for _, d in terms)
                row.domain.extend([-(1 << 63), c.capacity.offset * min(width, stop - begin)])
                rows += 1
            continue
        skipped += 1
    return {"bucket_rows": rows, "selectors": selectors, "skipped_cumulatives": skipped}
