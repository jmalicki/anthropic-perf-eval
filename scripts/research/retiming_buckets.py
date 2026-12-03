"""Test a fixed tape's retiming windows with exact pooled issue capacity."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.kernel_lift import Condensed
from scripts.research.interchangeable_cutoffs import CountedCutoffs, encode_counts
from scripts.research.retiming_calendar import build_bucket_calendar, interval_ends as interval_ends
from scripts.research.retiming_price_certificate import Graph
from scripts.research.retiming_thresholds import Threshold
from scripts.research.scratch_order_cut import tape_key
from scripts.research.solver_budget import budget_stop


@dataclass
class BucketModel:
    model: cp_model.CpModel
    groups: Condensed
    ends: list[int]
    lower: list[int]
    upper: list[int]
    cuts_by_group: list[list[int]]
    _thresholds: dict[Threshold, cp_model.IntVar]
    empty_domains: list[int]
    pooled_rows: int
    counted: CountedCutoffs | None = None

    @property
    def thresholds(self) -> dict[Threshold, cp_model.IntVar]:
        if self.counted is not None:
            raise ValueError("named cutoff constraints require the individual Boolean model")
        return self._thresholds

    def assignment(self, observation: cp_model.CpSolverSolutionCallback | cp_model.CpSolver) -> list[int]:
        """Return a zero-based bucket index for each condensed group."""
        selected = (
            self.counted.expand(observation)
            if self.counted is not None
            else {key for key, var in self.thresholds.items() if observation.value(var)}
        )
        return [
            bisect_left(
                self.ends,
                next(
                    (cut for cut in cuts if (job, cut) in selected),
                    self.upper[job],
                ),
            )
            for job, cuts in enumerate(self.cuts_by_group)
        ]


def build_bucket_model(
    graph: Graph,
    horizon: int,
    cuts: Iterable[int],
    *,
    advance: int | None = None,
    delay: int | None = None,
    count_interchangeable: bool = False,
    count_chains: bool = False,
) -> BucketModel:
    """Project fixed precedence edges to inclusive cuts and pool capacity within buckets.

    Every legal retiming induces a model assignment. A model assignment can
    group too much work at the same exact tick inside a multi-cycle bucket.
    """
    if count_interchangeable and count_chains:
        raise ValueError("choose either cutoff or whole-chain counting")
    calendar = build_bucket_calendar(graph, horizon, cuts, advance=advance, delay=delay)
    model = cp_model.CpModel()
    if calendar.empty_domains:
        model.add_bool_or([])
    counted = None
    thresholds = {}
    if count_interchangeable or count_chains:
        counted = encode_counts(model, calendar, whole_chains=count_chains)
    else:
        thresholds = {key: model.new_bool_var(f"by_{key[0]}_{key[1]}") for key in calendar.thresholds}
        for source, target in calendar.implications():
            model.add_implication(thresholds[source], thresholds[target])
        for row in calendar.capacities:
            expression = cp_model.LinearExpr.weighted_sum(
                [thresholds[key] for key, _ in row.terms], [coefficient for _, coefficient in row.terms]
            )
            model.add(expression <= row.available).with_name(f"pool_{row.bucket}_{row.resource}")
    return BucketModel(
        model,
        calendar.groups,
        calendar.ends,
        calendar.lower,
        calendar.upper,
        calendar.cuts_by_group,
        thresholds,
        calendar.empty_domains,
        len(calendar.capacities),
        counted,
    )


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
    if model.counted is not None:
        report["cutoff_count_variables"] = len(model.counted.counts)
        report["uncompressed_cutoffs"] = sum(map(len, model.counted.members))
    if status == cp_model.INFEASIBLE:
        report["verdict"] = "infeasible_in_scoped_window"
    elif status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        report["verdict"] = "feasible_coarse_assignment"
        report["group_buckets"] = model.assignment(solver)
    return report


def use_counted_cutoffs(override: bool | None, *, advance, delay, bucket_count, horizon) -> bool:
    """Default to counts for exact decisions within one tick of advance."""
    if override is not None:
        return override
    return advance == 1 and delay == 0 and bucket_count == horizon


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument(
        "--project-valu-shift", action="store_true", help="allow eligible VALUs to issue on eight simultaneous ALUs"
    )
    counting = parser.add_mutually_exclusive_group()
    counting.add_argument(
        "--count-interchangeable",
        action=argparse.BooleanOptionalAction,
        help="count interchangeable cutoffs (default for unit buckets with --advance 1 --delay 0)",
    )
    counting.add_argument(
        "--count-chains", action="store_true", help="use nondecreasing counts across interchangeable job chains"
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
    counted = not args.count_chains and use_counted_cutoffs(
        args.count_interchangeable, advance=args.advance, delay=args.delay, bucket_count=len(ends), horizon=args.horizon
    )
    model = build_bucket_model(
        graph,
        args.horizon,
        ends,
        advance=args.advance,
        delay=args.delay,
        count_interchangeable=counted,
        count_chains=args.count_chains,
    )
    report = {
        "tape_sha256": tape_key(kernel["instrs"]),
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "header_words": [7, 8],
        "operations": len(graph.cycles),
        "coissue_groups": len(model.groups.members),
        "horizon": args.horizon,
        "project_valu_shift": args.project_valu_shift,
        "count_interchangeable": counted,
        "count_chains": args.count_chains,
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
