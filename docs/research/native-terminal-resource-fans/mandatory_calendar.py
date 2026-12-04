"""Construct a fixed-mode compulsory-resource calendar from a native export."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2

from closure import RESERVE as RESERVE_SHA, SOURCE_SHA, add_choice_lags
from endpoint import close_bounds, read_model, require, signed_precedences
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import (
    enabled,
    hint_values,
    in_domain,
    makespan_objective,
    verify_assignment,
)

REDUCED_SHA = "31bcaec9d6c5e9a5aa1aa1503ed7e790d4160528a0addb99c9af8d5781bb1608"
KNOWN = {SOURCE_SHA: "primary", RESERVE_SHA: "reserve", REDUCED_SHA: "reduced"}
MIN, MAX = -(1 << 63), (1 << 63) - 1


def fixed_projection(source, bits, hint):
    """Specialize source guards and Boolean offsets exactly before extracting lags."""
    projected = cp_model_pb2.CpModelProto()
    projected.variables.extend(source.variables)
    for i in bits:
        projected.variables[i].domain[:] = [hint[i], hint[i]]
    counts = Counter()
    for row in source.constraints:
        if not enabled(row.enforcement_literal, hint):
            continue
        if row.HasField("bool_or"):
            require(any(enabled([lit], hint) for lit in row.bool_or.literals), "false source Boolean clause")
            counts["boolean_clauses"] += 1
        elif row.HasField("linear"):
            affine = row.linear
            terms = list(zip(affine.vars, affine.coeffs, strict=True))
            fixed = sum(k * hint[i] for i, k in terms if i in bits)
            free = [(i, k) for i, k in terms if i not in bits]
            if not free:
                require(in_domain(affine.domain, fixed), "false source Boolean row")
                counts["boolean_linear"] += 1
                continue
            unary = len(free) == 1 and free[0][1] == 1
            difference = sorted(k for _, k in free) == [-1, 1]
            if unary or difference:
                domain = [val if val in (MIN, MAX) else val - fixed for val in affine.domain]
                require(all(MIN <= val <= MAX for val in domain), "unsupported shifted row domain")
                out = projected.constraints.add().linear
                out.vars.extend(i for i, _ in free)
                out.coeffs.extend(k for _, k in free)
                out.domain.extend(domain)
                counts["fixed_source_difference_or_unary"] += 1
        elif row.HasField("lin_max"):
            out = projected.constraints.add()
            out.lin_max.CopyFrom(row.lin_max)
            counts["source_max_rows_offered_as_lags"] += 1
    return projected, counts


def calendar(raw):
    source_sha = sha256(raw).hexdigest()
    require(source_sha in KNOWN, "unsupported native source SHA-256")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(source)
    verify_assignment(source, hint)
    goal = makespan_objective(source)
    n = len(hint)
    bits = {i for i, var in enumerate(source.variables) if set(var.domain) <= {0, 1}}
    guarded = {max(lit, ~lit) for row in source.constraints for lit in row.enforcement_literal}
    guarded.update(max(lit, ~lit) for row in source.constraints for lit in row.bool_or.literals)
    guarded.update(max(lit, ~lit) for lit in source.assumptions)
    require(guarded <= bits, "nonbinary source guard")
    projected, checked = fixed_projection(source, bits, hint)
    _, direct, ordinary, unused = signed_precedences(projected)
    require(not unused, "projection still has guarded difference edges")
    groups = defaultdict(list)
    guarded_resources = Counter()
    tasks = task_list(source)
    for engine, clock, guard in tasks:
        if guard is None:
            groups[engine].append(clock)
        elif enabled([guard], hint):
            guarded_resources[engine] += 1

    order_edges = Counter()
    for engine, jobs in groups.items():
        require(len(jobs) == len(set(jobs)), "duplicate mandatory issue clock")
        jobs.sort(key=lambda i: (hint[i], i))
        cap = CAPACITY[engine]
        for predecessor, target in zip(jobs, jobs[cap:]):
            require(hint[target] >= hint[predecessor] + 1, "source hint violates calendar order")
            ordinary[target].add((predecessor, 1))
            ordinary[n + predecessor].add((n + target, 1))
            order_edges[engine] += 1

    bounds = close_bounds(direct, ordinary, {})
    values = bounds[:n]
    signed = values + [-x for x in values]
    require(all(type(x) is int for x in values), "noninteger potential")
    require(all(x >= bound for x, bound in zip(signed, bounds, strict=True)), "potential violates closed hull")
    require(
        all(signed[q] >= signed[p] + lag for q, edges in ordinary.items() for p, lag in edges),
        "potential violates signed edge",
    )
    require(all(value == hint[i] for i, value in enumerate(values) if i in bits), "changed donor bits")
    require(
        all(in_domain(var.domain, v) for var, v in zip(source.variables, values, strict=True)),
        "potential violates original variable domain",
    )
    require(
        not source.objective.domain or in_domain(source.objective.domain, values[goal]),
        "potential violates original objective domain",
    )
    require(enabled(source.assumptions, values), "potential violates original assumptions")
    before = len(source.constraints)
    add_choice_lags(source, {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]})
    for row in source.constraints[before:]:
        if enabled(row.enforcement_literal, values):
            require(row.HasField("linear"), "expected derived linear clock lag")
            expr = sum(k * values[i] for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True))
            require(in_domain(row.linear.domain, expr), "compulsory potential violates a derived choice lag")
    occupancy = Counter((engine, values[clock]) for engine, jobs in groups.items() for clock in jobs)
    require(
        all(units <= CAPACITY[engine] for (engine, _), units in occupancy.items()),
        "potential exceeds compulsory engine capacity",
    )
    stats = {}
    for engine, jobs in groups.items():
        stats[engine] = dict(
            jobs=len(jobs),
            order_edges=order_edges[engine],
            last_tick=max(values[i] for i in jobs),
            peak=max(units for (e, _), units in occupancy.items() if e == engine),
            omitted_active_guarded_jobs=guarded_resources[engine],
        )
    report = dict(
        source_sha256=source_sha,
        name=KNOWN[source_sha],
        incumbent_makespan=hint[goal],
        makespan=values[goal],
        last_compulsory_tick=max(t for _, t in occupancy),
        fixed_binary_variables=len(bits),
        source_guard_variables=len(guarded),
        retained_rows=dict(checked),
        derived_choice_lag_rows=len(source.constraints) - before,
        signed_edges=sum(map(len, ordinary.values())),
        engines=stats,
        potential_sha256=sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest(),
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="+", type=Path)
    parser.add_argument("--check", type=Path, help="compare against the archived receipt")
    args = parser.parse_args()
    expected = json.loads(args.check.read_text()) if args.check else None
    for path in args.source:
        result = calendar(read_model(path))
        if expected is not None:
            require(result == expected[result["name"]], f"receipt differs for {result['name']}")
        print(json.dumps(result, sort_keys=True), flush=True)
