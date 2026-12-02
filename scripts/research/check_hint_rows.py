"""Evaluate every constraint of an exported CP-SAT model on its (complete) solution hint.

CP-SAT only says "the solution hint is complete, but it is infeasible"; this names the rows. For
each violated constraint it prints the type, name, and the values involved. Supported: linear
(with enforcement), bool_or, bool_and, at_most_one, exactly_one, lin_max, interval (start + size
== end when present), cumulative and no_overlap (capacity per time point).

Usage: uv run python scripts/research/check_hint_rows.py MODEL.pb [--limit 20] [--solution SOL.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import load_model  # noqa: E402


def lit(x: int, val) -> int:
    return val(x) if x >= 0 else 1 - val(-x - 1)


def lin(expr, val) -> int:
    return sum(c * val(v) for v, c in zip(expr.vars, expr.coeffs)) + expr.offset


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--solution", help="JSON list of values instead of the hint")
    ap.add_argument(
        "--complete-only",
        action="store_true",
        help="evaluate only linear/Boolean rows whose variables are all hinted or fixed",
    )
    a = ap.parse_args()
    m = load_model(a.model)
    if a.solution:
        with open(a.solution) as f:
            sol = json.load(f)
        values = dict(enumerate(sol))
    else:
        values = dict(zip(m.solution_hint.vars, m.solution_hint.values))
    missing = set()

    def val(v):
        if v in values:
            return values[v]
        d = m.variables[v].domain
        if d[0] == d[-1]:
            return d[0]
        missing.add(v)
        return d[0]

    bad = []
    kinds = Counter()
    # domains
    for v, x in values.items():
        d = m.variables[v].domain
        if not any(d[i] <= x <= d[i + 1] for i in range(0, len(d), 2)):
            bad.append(("domain", m.variables[v].name or f"#{v}", x, list(d)))
            kinds["domain"] += 1

    def complete(c) -> bool:
        k = c.WhichOneof("constraint")
        vs = list(c.enforcement_literal)
        if k == "linear":
            vs += list(c.linear.vars)
        elif k in ("bool_or", "bool_and", "at_most_one", "exactly_one"):
            vs += list(getattr(c, k).literals)
        else:
            return True
        for x in vs:
            v = x if x >= 0 else -x - 1
            d = m.variables[v].domain
            if v not in values and d[0] != d[-1]:
                return False
        return True

    skipped = 0
    for ci, c in enumerate(m.constraints):
        k = c.WhichOneof("constraint")
        if a.complete_only and not complete(c):
            skipped += 1
            continue
        if c.enforcement_literal and not all(lit(e, val) for e in c.enforcement_literal):
            continue
        ok, info = True, None
        if k == "linear":
            s = sum(co * val(v) for v, co in zip(c.linear.vars, c.linear.coeffs))
            d = c.linear.domain
            ok = any(d[i] <= s <= d[i + 1] for i in range(0, len(d), 2))
            info = (
                s,
                list(d)[:4],
                [(m.variables[v].name or f"#{v}", co, val(v)) for v, co in zip(c.linear.vars, c.linear.coeffs)][:6],
            )
        elif k == "bool_or":
            ok = any(lit(x, val) for x in c.bool_or.literals)
        elif k == "bool_and":
            ok = all(lit(x, val) for x in c.bool_and.literals)
        elif k == "at_most_one":
            ok = sum(lit(x, val) for x in c.at_most_one.literals) <= 1
        elif k == "exactly_one":
            ok = sum(lit(x, val) for x in c.exactly_one.literals) == 1
        elif k == "lin_max":
            t = lin(c.lin_max.target, val)
            mx = max(lin(e, val) for e in c.lin_max.exprs)
            ok, info = t == mx, (t, mx)
        elif k == "interval":
            iv = c.interval
            s, z, e = lin(iv.start, val), lin(iv.size, val), lin(iv.end, val)
            ok, info = s + z == e, (s, z, e)
        elif k in ("cumulative", "no_overlap"):
            if k == "cumulative":
                ivs, dem, cap = c.cumulative.intervals, c.cumulative.demands, lin(c.cumulative.capacity, val)
            else:
                ivs, dem, cap = c.no_overlap.intervals, None, 1
            load = defaultdict(int)
            for j, ix in enumerate(ivs):
                ic = m.constraints[ix]
                if ic.enforcement_literal and not all(lit(e, val) for e in ic.enforcement_literal):
                    continue
                s, e = lin(ic.interval.start, val), lin(ic.interval.end, val)
                dm = lin(dem[j], val) if dem is not None else 1
                for tt in range(s, e):
                    load[tt] += dm
            over = [(tt, load[tt]) for tt in sorted(load) if load[tt] > cap]
            ok, info = not over, (cap, over[:5], len(over))
        else:
            continue
        if not ok:
            kinds[(k, "_".join(c.name.split("_")[:3]) if c.name else "")] += 1
            bad.append((k, c.name or f"#{ci}", info))
    print(f"{len(values)} hinted values, {len(missing)} unhinted non-fixed variables read as their lower bound")
    if a.complete_only:
        print(f"skipped {skipped} rows with unhinted variables")
    print(f"violations: {sum(kinds.values())}")
    for kk, n in kinds.most_common():
        print(f"  {n:5d}  {kk}")
    for b in bad[: a.limit]:
        print("  ", b)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
