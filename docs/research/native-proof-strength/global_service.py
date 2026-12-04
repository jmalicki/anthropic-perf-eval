"""Unconditional resource bounds using startup and drain windows relative to makespan."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from drain import complement_rules, drain_bound
from endpoint import WEIGHT, WEIGHTED_CAPACITY, close_bounds, read_model, require, signed_precedences, tighten
from optimizer import MAX, linear
from startup_choices import launch_bounds
from startup_compare import unique_variable
from vector_startup_bound import measure

HERE = Path(__file__).parent


def relative_bounds(model, makespan):
    n = len(model.variables)
    lo, high = model.variables[makespan].domain[0], model.variables[makespan].domain[-1]
    _, direct, ordinary, guarded = signed_precedences(model)
    # Every source difference x >= y + lag also holds for x' = x + high - M.
    # Literal guards retain their original truth values; only the arithmetic coordinates shift.
    edges = [*ordinary.items(), *((i, terms) for i, arms in guarded.items() for terms in arms.values())]
    require(all((i < n) == (j < n) for i, terms in edges for j, _ in terms), "expected same-sign difference graph")
    shifted = direct[:n] + [v - (high - lo) for v in direct[n:]]
    shifted[makespan], shifted[n + makespan] = high, -high
    closed = close_bounds(shifted, ordinary, complement_rules(guarded))
    conditional = defaultdict(dict)
    for i, arms in guarded.items():
        for literal, terms in arms.items():
            conditional[literal][i] = max(closed[j] + lag for j, lag in terms)
    return high, closed, ordinary, guarded, conditional


def geometry(raw):
    original = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    goal = unique_variable(model, "makespan")
    booleans = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, booleans)
    _, _, bounds, _, _, conditional = tighten(model)
    absolute = issues_with_consumer_deadlines(model, booleans, bounds, conditional)
    weights = Counter()
    for x in absolute:
        if x.guard is not None and x.resource in WEIGHT:
            weights[x.guard] += WEIGHT[x.resource]
    for x in absolute:
        if x.resource in WEIGHT and (x.guard is None or weights[x.guard] == weights[~x.guard]):
            require(x.release >= 0, "compulsory arithmetic may start before tick zero")
    high, bounds, g, guards, conditional = relative_bounds(model, goal)
    drain = drain_bound(model, high, bounds, g, guards, conditional)
    relative = issues_with_consumer_deadlines(model, booleans, bounds, conditional)
    opt = {}
    core = []
    for x, y in zip(absolute, relative, strict=True):
        require((x.interval, x.start, x.guard) == (y.interval, y.start, y.guard), "resource mismatch")
        if x.resource != "cumul_valu":
            continue
        if x.guard is None or weights[x.guard] == weights[~x.guard]:
            core.append(x)
        else:
            require(
                x.guard >= 0 and x.guard not in opt and x.release >= 4 and y.deadline < high - 3,
                "optional VALU may consume endpoint service",
            )
            opt[x.guard] = [x.release, high - y.deadline]
    require(
        len(opt) == 323 and len(core) == 6177 and all(x.guard is None or x.guard < 0 for x in core),
        "expected archived vector issue mix",
    )
    shifts = unique_variable(original, "total_shifted_ops")
    rows = [r for r in original.constraints if r.name == "total_shifted_ops_definition"]
    require(
        len(rows) == 1 and rows[0].HasField("linear") and not rows[0].enforcement_literal,
        "expected unguarded shift equality",
    )
    eq = rows[0].linear
    terms = Counter()
    for v, a in zip(eq.vars, eq.coeffs, strict=True):
        terms[v] += a
    expected = Counter(~x.guard for x in core if x.guard is not None)
    expected[shifts] -= 1
    require(list(eq.domain) == [0, 0] and expected == terms, "invalid shift count")
    return goal, shifts, opt, drain, len(core)


def build(raw, budget):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, shifts, optional, drain, vtotal = geometry(raw)
    lo, high = source.variables[goal].domain[0], source.variables[goal].domain[-1]
    require(lo >= 7 and drain["interval"] == [high - 3, high], "expected disjoint service windows")
    startup = list(launch_bounds(raw, high, 3, budget))
    weighted = startup[-1]
    (vector,) = measure(raw, high, [4], budget)
    require(
        weighted["status"] == vector["status"] == "OPTIMAL"
        and weighted["source_sha256"] == vector["source_sha256"] == sha256(raw).hexdigest(),
        "incomplete launch certificate",
    )
    cap = WEIGHTED_CAPACITY
    vcap = next(r.cumulative.capacity.offset for r in source.constraints if r.name == "cumul_valu")
    require(vcap == 6 and WEIGHT["cumul_valu"] == 8 and cap == 60, "unexpected capacities")
    credit = drain["three_clock_arithmetic_upper"]
    wfloor = drain["required_arithmetic_lanes"] + 6 * cap - weighted["upper"] - credit
    vfloor = vtotal + 7 * vcap - vector["bound"] - credit // 8
    ordered = sorted(optional)
    linear(source, "relative_global_arithmetic_service", [(goal, cap), *((g, -8) for g in ordered)], wfloor, MAX)
    linear(
        source, "relative_global_vector_service", [(goal, vcap), (shifts, 1), *((g, -1) for g in ordered)], vfloor, MAX
    )
    report = dict(
        source_sha256=sha256(raw).hexdigest(),
        candidate_sha256=sha256(source.SerializeToString(deterministic=True)).hexdigest(),
        makespan_domain=[lo, high],
        weighted_prefix=weighted,
        preceding_widths=startup[:-1],
        launch_proof_deterministic_time=sum(r["deterministic_time"] for r in startup) + vector["deterministic_time"],
        vector_prefix=vector,
        drain=drain,
        optional_vector_count=len(optional),
        min_optional_release=min(r for r, _ in optional.values()),
        min_optional_distance_to_end=min(d for _, d in optional.values()),
        arithmetic_rhs=wfloor,
        vector_rhs=vfloor,
    )
    return source, report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--budget", type=float, default=2)
    p.add_argument("--export", type=Path)
    p.add_argument("--compare", type=float, help="matched deterministic budget on the original objective")
    args = p.parse_args()
    raw = read_model(args.source)
    model, stats = build(raw, args.budget)
    if args.export:
        with args.export.open("xb") as f:
            f.write(model.SerializeToString(deterministic=True))
    print(json.dumps(stats), flush=True)
    if args.compare:
        from cpsat_lab import compare_proof_effort

        print(json.dumps(compare_proof_effort(raw, model, deterministic_budget=args.compare)), flush=True)


if __name__ == "__main__":
    main()
