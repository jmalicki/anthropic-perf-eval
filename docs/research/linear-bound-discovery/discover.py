"""Search small sets of linear row sides for an implied integer variable bound."""

import argparse
from collections import Counter
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
from math import gcd
from pathlib import Path
import re

from ortools.sat import cp_model_pb2


MIN, MAX = -(1 << 63), (1 << 63) - 1


@dataclass
class Inequality:
    # sum(lhs[i] * x[i]) >= rhs, using nonnegative integer weights on the listed sides
    lhs: dict
    rhs: int
    weights: dict


def materialize(model, weights):
    lhs = Counter()
    rhs = 0
    guards = set()
    for (index, side), weight in weights.items():
        if type(weight) is not int or weight < 1 or not 0 <= index < len(model.constraints):
            raise ValueError("invalid premise index or nonpositive multiplier")
        row = model.constraints[index]
        if not row.HasField("linear") or not row.linear.domain or side not in ("lower", "upper"):
            raise ValueError("expected a finite linear row side")
        sign = 1 if side == "lower" else -1
        endpoint = row.linear.domain[0] if sign == 1 else row.linear.domain[-1]
        if (side, endpoint) in (("lower", MIN), ("upper", MAX)):
            raise ValueError("unbounded side")
        for var, coeff in zip(row.linear.vars, row.linear.coeffs, strict=True):
            if not 0 <= var < len(model.variables):
                raise ValueError("invalid source variable")
            lhs[var] += sign * weight * coeff
        rhs += sign * weight * endpoint
        guards.update(row.enforcement_literal)
    if any(~g in guards for g in guards):
        raise ValueError("premises have contradictory guards")
    return Inequality({v: k for v, k in lhs.items() if k}, rhs, weights), sorted(guards)


def integer_bound(model, row, target):
    coefficient = row.lhs.get(target, 0)
    if coefficient <= 0:
        return None
    maximum = sum(a * model.variables[v].domain[-1 if a > 0 else 0] for v, a in row.lhs.items() if v != target)
    return -((maximum - row.rhs) // coefficient)


def cancel(model, pos, neg, pivot):
    p, n = pos.lhs[pivot], -neg.lhs[pivot]
    divisor = gcd(p, n)
    weights = Counter({r: w * (n // divisor) for r, w in pos.weights.items()})
    weights.update({r: w * (p // divisor) for r, w in neg.weights.items()})
    common = gcd(*weights.values())
    return materialize(model, {r: w // common for r, w in weights.items()})[0]


def discover(model, rows, target, guards=(), max_pairs=10000):
    """Return the strongest checked lower bound encountered in this bounded elimination order."""
    guards = set(guards)
    if any(~lit in guards for lit in guards) or type(max_pairs) is not int or max_pairs < 0:
        raise ValueError("expected consistent guards and a nonnegative pair limit")
    for literal in guards:
        var = max(literal, ~literal)
        if var >= len(model.variables) or not (
            0 <= model.variables[var].domain[0] <= model.variables[var].domain[-1] <= 1
        ):
            raise ValueError("guard must refer to a Boolean variable")
    if not 0 <= target < len(model.variables):
        raise ValueError("invalid target")
    pool = []
    for index in sorted(set(rows)):
        if not 0 <= index < len(model.constraints):
            raise ValueError("invalid row index")
        row = model.constraints[index]
        if not row.HasField("linear") or not row.linear.domain or not set(row.enforcement_literal) <= guards:
            continue
        for side, endpoint, infinity in (("lower", 0, MIN), ("upper", -1, MAX)):
            if row.linear.domain[endpoint] != infinity:
                pool.append(materialize(model, {(index, side): 1})[0])
    initial = len(pool)
    best = None
    best_bound = model.variables[target].domain[0]

    def consider(row):
        nonlocal best, best_bound
        value = integer_bound(model, row, target)
        if value is not None and value > best_bound:
            best, best_bound = row, value

    for row in pool:
        consider(row)
    attempts = 0
    limited = False
    while pool:
        positive = Counter(v for row in pool for v, a in row.lhs.items() if a > 0 and v != target)
        negative = Counter(v for row in pool for v, a in row.lhs.items() if a < 0 and v != target)
        candidates = positive.keys() & negative.keys()
        if not candidates:
            break
        pivot = min(candidates, key=lambda v: (positive[v] * negative[v], v))
        # Keep one proof per distinct inequality for this elimination step.
        next_rows = {(tuple(sorted(r.lhs.items())), r.rhs): r for r in pool if pivot not in r.lhs}
        plus = [r for r in pool if r.lhs.get(pivot, 0) > 0]
        minus = [r for r in pool if r.lhs.get(pivot, 0) < 0]
        for p in plus:
            for n in minus:
                if attempts == max_pairs:
                    limited = True
                    break
                attempts += 1
                result = cancel(model, p, n, pivot)
                consider(result)
                next_rows.setdefault((tuple(sorted(result.lhs.items())), result.rhs), result)
            if limited:
                break
        if limited:
            break
        pool = list(next_rows.values())
    report = dict(
        target=target,
        name=model.variables[target].name,
        source_lower=model.variables[target].domain[0],
        bound=best_bound,
        input_sides=initial,
        max_pairs=max_pairs,
        pairs_tried=attempts,
        pair_budget_reached=limited,
    )
    if best:
        checked, used_guards = materialize(model, best.weights)
        if integer_bound(model, checked, target) != best_bound:
            raise ValueError("failed to reconstruct discovered bound")
        report.update(
            guards=used_guards,
            rhs=checked.rhs,
            target_coefficient=checked.lhs[target],
            residual_variables=len(checked.lhs) - 1,
            sides=[
                dict(row=i, name=model.constraints[i].name, side=s, weight=w)
                for (i, s), w in sorted(best.weights.items())
            ],
        )
    return report


def named(model, name):
    hits = [i for i, var in enumerate(model.variables) if var.name == name]
    if len(hits) != 1:
        raise ValueError(f"expected one variable named {name!r}")
    return hits[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--rows", required=True, help="full-match regex on constraint names")
    parser.add_argument("--target", required=True)
    parser.add_argument("--guard", action="append", default=[], help="required true literal, prefix ! for false")
    parser.add_argument("--max-pairs", type=int, default=10000)
    args = parser.parse_args()
    raw = args.model.read_bytes()
    if args.model.suffix == ".gz":
        raw = gzip.decompress(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    pattern = re.compile(args.rows)
    rows = [i for i, c in enumerate(model.constraints) if pattern.fullmatch(c.name)]
    if not rows:
        raise ValueError("no matching source rows")
    guards = [~named(model, g[1:]) if g.startswith("!") else named(model, g) for g in args.guard]
    report = discover(model, rows, named(model, args.target), guards, args.max_pairs)
    print(json.dumps(dict(source_sha256=sha256(raw).hexdigest(), row_pattern=args.rows, **report), indent=2))


if __name__ == "__main__":
    main()
