"""Test a fixed tape's retiming windows with exact pooled issue capacity."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.kernel_lift import Condensed
from scripts.research.retiming_price_certificate import Certificate, Graph, collapse, integer
from scripts.research.retiming_thresholds import Threshold, projected_implications
from scripts.research.scratch_order_cut import tape_key
from scripts.research.solver_budget import budget_stop


def interval_ends(horizon: int, head: int, tail: int, interior_width: int | None = None) -> list[int]:
    """Inclusive bucket ends, with unit buckets at the endpoints."""
    integer(horizon, "horizon", 1)
    start = min(integer(head, "first endpoint count"), horizon)
    stop = max(start, horizon - integer(tail, "last endpoint count"))
    if interior_width is not None:
        integer(interior_width, "interior width", 1)
    ends = list(range(start))
    if start < stop:
        if interior_width is not None:
            ends.extend(range(start + interior_width - 1, stop - 1, interior_width))
        ends.append(stop - 1)
    ends.extend(range(stop, horizon))
    return ends


@dataclass
class BucketModel:
    model: cp_model.CpModel
    groups: Condensed
    ends: list[int]
    lower: list[int]
    upper: list[int]
    cuts_by_group: list[list[int]]
    thresholds: dict[Threshold, cp_model.IntVar]
    empty_domains: list[int]
    pooled_rows: int

    def assignment(self, observation: cp_model.CpSolverSolutionCallback | cp_model.CpSolver) -> list[int]:
        """Return a zero-based bucket index for each condensed group."""
        return [
            bisect_left(
                self.ends,
                next(
                    (cut for cut in cuts if observation.value(self.thresholds[job, cut])),
                    self.upper[job],
                ),
            )
            for job, cuts in enumerate(self.cuts_by_group)
        ]


def build_bucket_model(
    graph: Graph, horizon: int, cuts: Iterable[int], *, advance: int | None = None, delay: int | None = None
) -> BucketModel:
    """Project fixed precedence edges to inclusive cuts and pool capacity within buckets.

    Every legal retiming induces a model assignment. A model assignment can
    group too much work at the same exact tick inside a multi-cycle bucket.
    """
    integer(horizon, "horizon", 1)
    for name, value in (("advance", advance), ("delay", delay)):
        if value is not None:
            integer(value, name)
    ends = sorted({integer(t, "inclusive cut") for t in cuts} | {horizon - 1})
    if ends[-1] != horizon - 1:
        raise ValueError("inclusive cuts must be below the horizon")

    # Missing limits allow the whole horizon, irrespective of the source tick.
    earlier = max(graph.cycles) if advance is None else advance
    later = horizon - 1 if delay is None else delay
    groups, lower, upper, demand = collapse(graph, Certificate(horizon, earlier, later, ()))
    model = cp_model.CpModel()
    empty = [j for j, (lo, hi) in enumerate(zip(lower, upper, strict=True)) if lo > hi]
    if empty:
        model.add_bool_or([])
        return BucketModel(model, groups, ends, lower, upper, [], {}, empty, 0)

    cuts_by_group = [ends[bisect_left(ends, lo) : bisect_left(ends, hi)] for lo, hi in zip(lower, upper, strict=True)]
    thresholds = {
        (job, cut): model.new_bool_var(f"by_{job}_{cut}")
        for job, group_cuts in enumerate(cuts_by_group)
        for cut in group_cuts
    }
    for job, group_cuts in enumerate(cuts_by_group):
        for earlier_cut, later_cut in zip(group_cuts, group_cuts[1:]):
            model.add_implication(thresholds[job, earlier_cut], thresholds[job, later_cut])
    last_pair = None
    for source, target in projected_implications(groups, lower, upper, thresholds, thresholds):
        pair = source, target[0]
        # Targets arrive ordered by group and increasing cutoff. The first
        # target implies every later target in that same group by monotonicity.
        if target[0] != source[0] and pair != last_pair:
            model.add_implication(thresholds[source], thresholds[target])
        last_pair = pair

    fixed = Counter()
    terms = defaultdict(list)
    for job, resources in enumerate(demand):
        first = bisect_left(ends, lower[job])
        last = bisect_left(ends, upper[job])
        previous = None
        for bucket in range(first, last + 1):
            current = thresholds[job, ends[bucket]] if bucket != last else None
            for engine, count in resources.items():
                key = bucket, engine
                if current is None:
                    fixed[key] += count
                else:
                    terms[key].append((current, count))
                if previous is not None:
                    terms[key].append((previous, -count))
            previous = current

    rows = 0
    start = 0
    for bucket, end in enumerate(ends):
        width = end + 1 - start
        for engine, capacity in sorted(graph.capacities.items()):
            key = bucket, engine
            available = width * capacity - fixed[key]
            row = terms[key]
            if sum(max(0, coefficient) for _, coefficient in row) > available:
                expression = cp_model.LinearExpr.weighted_sum(
                    [variable for variable, _ in row], [coefficient for _, coefficient in row]
                )
                model.add(expression <= available).with_name(f"pool_{bucket}_{engine}")
                rows += 1
        start = end + 1
    return BucketModel(model, groups, ends, lower, upper, cuts_by_group, thresholds, [], rows)


def solve_buckets(model: BucketModel, deterministic_time: float, wall_backstop: float) -> dict:
    if not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("deterministic time must be finite and positive")
    if not math.isfinite(wall_backstop) or wall_backstop <= 0:
        raise ValueError("wall backstop must be finite and positive")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = deterministic_time
    solver.parameters.max_time_in_seconds = wall_backstop
    status = solver.solve(model.model)
    name = solver.status_name(status)
    used = solver.response_proto.deterministic_time
    stop = budget_stop(name, used, deterministic_time, solver.wall_time, wall_backstop)
    report = {
        "solver_status": name,
        "verdict": "incomplete",
        "stop": stop,
        "deterministic_budget": deterministic_time,
        "deterministic_time": used,
        "wall_backstop": wall_backstop,
        "branches": solver.num_branches,
        "variables": len(model.model.proto.variables),
        "constraints": len(model.model.proto.constraints),
        "pooled_capacity_rows": model.pooled_rows,
        "empty_domains": len(model.empty_domains),
        "bucket_ends": model.ends,
    }
    if status == cp_model.INFEASIBLE:
        report["verdict"] = "infeasible_in_scoped_window"
    elif status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        report["verdict"] = "feasible_coarse_assignment"
        report["group_buckets"] = model.assignment(solver)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument(
        "--project-valu-shift", action="store_true", help="allow eligible VALUs to issue on eight simultaneous ALUs"
    )
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--advance", type=int, help="maximum ticks earlier than the original issue")
    parser.add_argument("--delay", type=int, help="maximum ticks later than the original issue")
    parser.add_argument("--endpoints", nargs=2, type=int, default=(4, 2), metavar=("HEAD", "TAIL"))
    parser.add_argument("--interior-width", type=int, help="maximum width of an interior bucket")
    parser.add_argument("--deterministic-time", type=float, default=4.0)
    parser.add_argument("--wall-backstop", type=float, default=300.0)
    parser.add_argument("--report", type=Path, help="write the complete JSON report and any group assignment")
    args = parser.parse_args()
    raw = args.kernel.read_bytes()
    kernel = json.loads(raw)
    graph = Graph.from_tape(kernel, project_valu_shift=args.project_valu_shift)
    ends = interval_ends(args.horizon, *args.endpoints, args.interior_width)
    model = build_bucket_model(graph, args.horizon, ends, advance=args.advance, delay=args.delay)
    report = {
        "tape_sha256": tape_key(kernel["instrs"]),
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "header_words": [7, 8],
        "operations": len(graph.cycles),
        "coissue_groups": len(model.groups.members),
        "horizon": args.horizon,
        "project_valu_shift": args.project_valu_shift,
        "advance": args.advance,
        "delay": args.delay,
        "endpoints": args.endpoints,
        "interior_width": args.interior_width,
        **solve_buckets(model, args.deterministic_time, args.wall_backstop),
    }
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({key: value for key, value in report.items() if key != "group_buckets"}))
    else:
        print(json.dumps(report))
    return 2 if report["verdict"] == "incomplete" else 0


if __name__ == "__main__":
    raise SystemExit(main())
