"""Compare full CP-SAT with LP-guided neighborhoods for an integer bucket calendar."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from dataclasses import asdict, dataclass
from decimal import Decimal
import gzip
import hashlib
import json
import math
from pathlib import Path
import re

from ortools.glop import parameters_pb2
from ortools.math_opt.python import mathopt
from ortools.sat.python import cp_model

from scripts.research.retiming_calendar import BucketCalendar, build_bucket_calendar, interval_ends
from scripts.research.retiming_price_certificate import Graph
from scripts.research.retiming_thresholds import Threshold

# Above this size the reachability bitsets can dominate the model's memory.
REDUCTION_LIMIT = 12_000


def threshold_order(calendar: BucketCalendar):
    """Transitive reduction of threshold inequalities, shared by LP and both CP arms."""
    if calendar.empty_domains:
        return ()
    if len(calendar.thresholds) > REDUCTION_LIMIT:
        return tuple(calendar.implications())
    keys = [(group, cutoff) for group in reversed(calendar.groups.order) for cutoff in calendar.cuts_by_group[group]]
    position = {key: index for index, key in enumerate(keys)}
    direct = [set() for _ in keys]
    for a, b in calendar.implications():
        i, j = position[a], position[b]
        if i >= j:
            raise ValueError("threshold implications are not ordered")
        direct[i].add(j)
    reachable = [0] * len(keys)
    reduced: list[list[int]] = [[] for _ in keys]
    for i in reversed(range(len(keys))):
        for j in sorted(direct[i]):
            bit = 1 << (len(keys) - 1 - j)
            if not reachable[i] & bit:
                reduced[i].append(j)
                reachable[i] |= reachable[j] | bit
    return tuple((keys[i], keys[j]) for i, targets in enumerate(reduced) for j in targets)


@dataclass(frozen=True)
class Relaxation:
    status: str
    deterministic_time: float | None
    simplex_iterations: int
    values: dict[Threshold, float] | None


# The public GLOP solve statistics expose iterations and wall time. The
# progress callback currently reports consumed deterministic time as text.
_GLOP_TIME = re.compile(r"^\s*Deterministic[_ ]time\s*[:=]\s*([\d.eE+-]+)\s*$", re.IGNORECASE)


def relax(calendar, implications, budget):
    model = mathopt.Model()
    variables = {key: model.add_variable(lb=0, ub=1) for key in calendar.thresholds}
    for a, b in implications:
        model.add_linear_constraint(variables[a] <= variables[b])
    for row in calendar.capacities:
        model.add_linear_constraint(
            expr=mathopt.fast_sum(weight * variables[key] for key, weight in row.terms), ub=row.available
        )
    work = None

    def log(lines):
        nonlocal work
        for line in lines:
            if match := _GLOP_TIME.fullmatch(line):
                work = match[1]

    params = mathopt.SolveParameters(
        glop=parameters_pb2.GlopParameters(
            max_deterministic_time=budget, use_dual_simplex=True, num_omp_threads=1, log_search_progress=True
        )
    )
    result = mathopt.solve(model, mathopt.SolverType.GLOP, params=params, msg_cb=log)
    values = (
        {key: result.variable_values(variable) for key, variable in variables.items()}
        if result.has_primal_feasible_solution()
        else None
    )
    consumed = None
    charged = budget
    if work is not None:
        # GLOP prints rounded work. Reserve one last-place unit on top of
        # every nonzero reading so the next solver accounts for that precision.
        reported = Decimal(work)
        exponent = reported.as_tuple().exponent
        if not isinstance(exponent, int) or reported < 0:
            raise ValueError("GLOP reported invalid deterministic work")
        consumed = float(reported)
        charged = consumed + float(Decimal(1).scaleb(exponent)) if consumed else 0.0
    return Relaxation(result.termination.reason.name, consumed, result.solve_stats.simplex_iterations, values), charged


def integral_fixes(values, tolerance):
    return {key: nearest for key, value in values.items() if abs(value - (nearest := int(value >= 0.5))) <= tolerance}


@dataclass(frozen=True)
class Attempt:
    mode: str
    status: str
    fixed_thresholds: int
    deterministic_budget: float
    deterministic_time: float
    branches: int


def solve_cp(calendar, implications, budget, mode, fixed, hints):
    model = cp_model.CpModel()
    variables = {}
    for key in calendar.thresholds:
        if key in fixed:
            variables[key] = fixed[key]
        else:
            variable = variables[key] = model.new_bool_var("")
            model.add_hint(variable, hints[key])
    for source, target in implications:
        a, b = variables[source], variables[target]
        if fixed.get(source) != 0 and fixed.get(target) != 1:
            model.add(a <= b)
    for row in calendar.capacities:
        model.add(sum(variables[key] * weight for key, weight in row.terms) <= row.available)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    attempt = Attempt(
        mode,
        solver.status_name(status),
        len(fixed),
        budget,
        solver.response_proto.deterministic_time,
        solver.num_branches,
    )
    values = (
        {key: solver.value(variable) for key, variable in variables.items()}
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        else None
    )
    return attempt, values


def reconstruct(calendar, values, preferred):
    """Restore concrete issue ticks from a projected threshold assignment."""
    if values.keys() != set(calendar.thresholds) or any(type(v) is not int or v not in (0, 1) for v in values.values()):
        raise ValueError("expected one Boolean assignment for every projected threshold")
    lo, hi = calendar.lower.copy(), calendar.upper.copy()
    for (group, cutoff), truth in values.items():
        if truth:
            hi[group] = min(hi[group], cutoff)
        else:
            lo[group] = max(lo[group], cutoff + 1)
    for group in reversed(calendar.groups.order):
        for child, lag in calendar.groups.succs[group]:
            hi[group] = min(hi[group], hi[child] - lag)
    for group in calendar.groups.order:
        for parent, lag in calendar.groups.preds[group]:
            lo[group] = max(lo[group], lo[parent] + lag)
        if lo[group] > hi[group]:
            raise ValueError("threshold assignment cannot satisfy the original precedence")
        first = calendar.groups.members[group][0]
        lo[group] = max(lo[group], min(hi[group], preferred[first]))
    if any(truth != (lo[group] <= cutoff) for (group, cutoff), truth in values.items()):
        raise ValueError("reconstructed issues disagree with their thresholds")
    return [lo[group] for group in calendar.groups.group]


def verify_assignment(graph, calendar, times):
    """Check original graph edges, tick bounds, and pooled capacity using integers."""
    if len(times) != len(graph.cycles):
        raise ValueError("calendar must issue every original operation")
    pooled = Counter()
    per_tick = Counter()
    widths = [stop - start for start, stop in zip([-1, *calendar.ends[:-1]], calendar.ends, strict=True)]
    for i, (tick, demand) in enumerate(zip(times, graph.demand, strict=True)):
        group = calendar.groups.group[i]
        if type(tick) is not int or not calendar.lower[group] <= tick <= calendar.upper[group]:
            raise ValueError(f"operation {i} is outside its issue bounds")
        if any(times[pred] + lag > tick for pred, lag in graph.predecessors[i]):
            raise ValueError(f"operation {i} violates an original dependency")
        bucket = bisect_left(calendar.ends, tick)
        for resource, amount in demand.items():
            per_tick[tick, resource] += amount
            pooled[bucket, resource] += amount
    if any(total > widths[bucket] * graph.capacities[resource] for (bucket, resource), total in pooled.items()):
        raise ValueError("reconstructed calendar exceeds pooled capacity")
    violations = Counter()
    for (_, resource), total in per_tick.items():
        if total > graph.capacities[resource]:
            violations[resource] += 1
    return dict(sorted(violations.items()))


def search(graph, calendar, implications, budget, *, lp_budget=0.0, tolerance=1e-7):
    if not math.isfinite(budget) or budget <= 0 or not math.isfinite(lp_budget) or lp_budget < 0:
        raise ValueError("expected a positive total deterministic budget and nonnegative LP limit")
    if not math.isfinite(tolerance) or not 0 <= tolerance < 0.5:
        raise ValueError("integrality tolerance must be in [0, 0.5)")
    if calendar.empty_domains:
        return {"status": "precedence_infeasible", "attempts": [], "times": None}
    hints = {
        (group, cutoff): int(graph.cycles[calendar.groups.members[group][0]] <= cutoff)
        for group, cutoff in calendar.thresholds
    }
    attempts = []
    relaxation = None
    cp_work = 0.0
    charged = 0.0
    times = None
    if lp_budget:
        relaxation, charged = relax(calendar, implications, min(budget, lp_budget))
        if relaxation.values is not None:
            fixes = integral_fixes(relaxation.values, tolerance)
            agreed = {key: truth for key, truth in fixes.items() if truth == hints[key]}
            lp_hints = {key: int(value >= 0.5) for key, value in relaxation.values.items()}
            for mode, fixed, fraction in (("lp_integral", fixes, 0.25), ("lp_source_agreement", agreed, 0.5)):
                remaining = budget - charged - cp_work
                if remaining <= 0 or not fixed or (attempts and fixed == fixes):
                    continue
                attempt, values = solve_cp(calendar, implications, remaining * fraction, mode, fixed, lp_hints)
                attempts.append(attempt)
                cp_work += attempt.deterministic_time
                if values is not None:
                    times = reconstruct(calendar, values, graph.cycles)
                    break
    remaining = budget - charged - cp_work
    if times is None and remaining > 0:
        attempt, values = solve_cp(calendar, implications, remaining, "unrestricted", {}, hints)
        attempts.append(attempt)
        cp_work += attempt.deterministic_time
        if values is not None:
            times = reconstruct(calendar, values, graph.cycles)
    violations = None if times is None else verify_assignment(graph, calendar, times)
    if times is not None:
        status = "bucket_feasible" if violations else "tick_capacity_feasible"
    elif attempts and attempts[-1].mode == "unrestricted" and attempts[-1].status == "INFEASIBLE":
        status = "bucket_infeasible"
    else:
        status = "unresolved"
    lp = None
    total_work = cp_work
    if relaxation is not None:
        total_work = None if relaxation.deterministic_time is None else relaxation.deterministic_time + cp_work
        lp = {
            "status": relaxation.status,
            "simplex_iterations": relaxation.simplex_iterations,
            "deterministic_time": relaxation.deterministic_time,
            "budget_charge": charged,
        }
    return {
        "status": status,
        "times": times,
        "tick_overflow_rows_by_resource": violations,
        "lp": lp,
        "attempts": [asdict(attempt) for attempt in attempts],
        "cp_deterministic_time": cp_work,
        "total_deterministic_time": total_work,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="compact graph, kernel_lift graph or kernel tape, optionally gzipped")
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--endpoints", type=int, nargs=2, metavar=("HEAD", "TAIL"), default=(8, 6))
    parser.add_argument("--interior-width", type=int)
    parser.add_argument("--advance", type=int)
    parser.add_argument("--delay", type=int)
    parser.add_argument("--project-valu-shift", action="store_true")
    parser.add_argument("--mode", choices=("full", "lp", "both"), default="both")
    parser.add_argument("--deterministic-time", type=float, default=4.0, help="total budget per arm")
    parser.add_argument(
        "--lp-deterministic-time", type=float, default=1.0, help="GLOP limit within the LP arm's budget"
    )
    parser.add_argument("--report", type=Path, help="new JSON file including every verified issue tick")
    args = parser.parse_args()
    if args.report and args.report.exists():
        parser.error(f"report already exists: {args.report}")
    source = args.input.read_bytes()
    data = json.loads(gzip.decompress(source) if args.input.suffix == ".gz" else source)
    graph = Graph.from_json(data, project_valu_shift=args.project_valu_shift)
    ends = interval_ends(args.horizon, *args.endpoints, args.interior_width)
    calendar = build_bucket_calendar(graph, args.horizon, ends, advance=args.advance, delay=args.delay)
    implications = threshold_order(calendar)
    report = {
        "input_sha256": hashlib.sha256(source).hexdigest(),
        "horizon": args.horizon,
        "bucket_ends": ends,
        "advance": args.advance,
        "delay": args.delay,
        "project_valu_shift": calendar.scope.project_valu_shift,
        "thresholds": len(calendar.thresholds),
        "implications": len(implications),
        "capacity_rows": len(calendar.capacities),
        "deterministic_budget_per_arm": args.deterministic_time,
        "results": {},
    }
    for mode in ("full", "lp") if args.mode == "both" else (args.mode,):
        report["results"][mode] = search(
            graph,
            calendar,
            implications,
            args.deterministic_time,
            lp_budget=args.lp_deterministic_time if mode == "lp" else 0.0,
        )
    if args.report:
        with args.report.open("x") as stream:
            json.dump(report, stream, separators=(",", ":"), allow_nan=False)
            stream.write("\n")
    for result in report["results"].values():
        result.pop("times")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
