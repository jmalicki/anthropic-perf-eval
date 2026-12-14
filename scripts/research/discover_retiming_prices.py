"""Discover integer retiming price certificates from a sparse bucket LP."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ortools.linear_solver import pywraplp

from scripts.research.retiming_calendar import BucketCalendar, CapacityRow, build_bucket_calendar, interval_ends
from scripts.research.retiming_price_certificate import Certificate, Graph, Price, Result, verify
from scripts.research.scratch_order_cut import tape_key

PRICE_SCALES = (1, 2, 4, 8, 16, 60, 1024, 10_000)


@dataclass(frozen=True)
class Discovery:
    solver_status: str
    lp_iterations: int
    total_slack: float | None
    number_of_variables: int
    number_of_rows: int
    prices_checked: int
    scale: int | None
    certificate: Certificate | None
    verification: Result | None


def price_scales(duals: list[float]) -> tuple[int, ...]:
    """Try small integer ratios suggested by the LP before generic rounding."""
    scale = 1
    for dual in set(duals):
        weight = max(0.0, -dual)
        ratio = Fraction(weight).limit_denominator(128)
        if abs(float(ratio) - weight) > 1e-7:
            return PRICE_SCALES
        scale = math.lcm(scale, ratio.denominator)
        if scale > max(PRICE_SCALES):
            return PRICE_SCALES
    # Every candidate, including this one, goes through exact verification.
    return tuple(dict.fromkeys((1, scale, *PRICE_SCALES)))


def rounded_prices(rows: list[CapacityRow], duals: list[float], scale: int) -> tuple[Price, ...]:
    """Convert float capacity multipliers to nonnegative integer interval weights."""
    # Capacity rows are upper bounds in a minimization model. Their duals
    # are nonpositive, and a unit-priced slack bounds their magnitude by one.
    weighted = [
        Price(row.resource, row.start, row.stop, weight)
        for row, dual in zip(rows, duals, strict=True)
        if (weight := round(max(0.0, -dual) * scale))
    ]
    divisor = math.gcd(*(price.weight for price in weighted)) or 1
    result: list[Price] = []
    for price in sorted(weighted, key=lambda p: (p.resource, p.start)):
        price = Price(price.resource, price.start, price.stop, price.weight // divisor)
        if result and (previous := result[-1]).resource == price.resource:
            if previous.stop == price.start and previous.weight == price.weight:
                result[-1] = Price(previous.resource, previous.start, price.stop, price.weight)
                continue
        result.append(price)
    return tuple(result)


def discover(graph: Graph, calendar: BucketCalendar, deterministic_time: float) -> Discovery:
    if not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("deterministic time must be finite and positive")
    scope = calendar.scope
    if calendar.empty_domains:
        result = verify(graph, scope)
        if result.status != "precedence_infeasible":
            raise RuntimeError("exact proof did not confirm the calendar's empty domains")
        return Discovery("skipped_precedence", 0, None, 0, 0, 0, None, scope, result)

    solver = pywraplp.Solver.CreateSolver("GLOP")
    if not solver:
        raise RuntimeError("GLOP is not available")
    if not solver.SetSolverSpecificParametersAsString(
        f"max_deterministic_time: {deterministic_time!r} use_dual_simplex: true num_omp_threads: 1"
    ):
        raise RuntimeError("GLOP rejected its deterministic budget")
    infinite = solver.infinity()
    variables = {key: solver.NumVar(0, 1, "") for key in calendar.thresholds}
    for source, target in calendar.implications():
        row = solver.RowConstraint(-infinite, 0, "")
        row.SetCoefficient(variables[source], 1)
        row.SetCoefficient(variables[target], -1)

    objective = solver.Objective()
    objective.SetMinimization()
    capacity_rows = []
    for pooled in calendar.capacities:
        slack = solver.NumVar(0, infinite, "")
        objective.SetCoefficient(slack, 1)
        row = solver.RowConstraint(-infinite, pooled.available, "")
        for key, amount in pooled.terms:
            row.SetCoefficient(variables[key], amount)
        row.SetCoefficient(slack, -1)
        capacity_rows.append(row)

    status = solver.Solve()
    status_name = {
        solver.OPTIMAL: "optimal",
        solver.FEASIBLE: "feasible",
        solver.INFEASIBLE: "infeasible",
        solver.UNBOUNDED: "unbounded",
        solver.ABNORMAL: "abnormal",
        solver.MODEL_INVALID: "model_invalid",
        solver.NOT_SOLVED: "not_solved",
    }.get(status, f"unknown_{status}")
    iterations = solver.iterations()
    stats = solver.NumVariables(), solver.NumConstraints()
    total_slack = objective.Value() if status in (solver.OPTIMAL, solver.FEASIBLE) else None
    if status != solver.OPTIMAL or total_slack is None or not math.isfinite(total_slack) or total_slack <= 1e-7:
        return Discovery(status_name, iterations, total_slack, *stats, 0, None, None, None)
    duals = [row.dual_value() for row in capacity_rows]
    if any(not math.isfinite(dual) or dual < -1 - 1e-7 for dual in duals):
        return Discovery(status_name, iterations, total_slack, *stats, 0, None, None, None)

    checked = set()
    for scale in price_scales(duals):
        prices = rounded_prices(calendar.capacities, duals, scale)
        if not prices or prices in checked:
            continue
        checked.add(prices)
        certificate = replace(scope, prices=prices)
        result = verify(graph, certificate)
        if result.status == "capacity_infeasible":
            return Discovery(status_name, iterations, total_slack, *stats, len(checked), scale, certificate, result)
    return Discovery(status_name, iterations, total_slack, *stats, len(checked), None, None, None)


def require_new_output(source: Path, destination: Path) -> None:
    try:
        destination.lstat()
    except FileNotFoundError:
        return
    try:
        aliases_source = destination.samefile(source)
    except FileNotFoundError:
        aliases_source = False
    if aliases_source:
        raise ValueError("certificate path aliases the source input")
    raise FileExistsError(f"certificate path already exists: {destination}. Choose a new path.")


def write_certificate(destination: Path, certificate: Certificate) -> None:
    # Publish the complete file atomically. link fails if any entry, including
    # a symlink to the input, appeared at the destination during discovery.
    encoded = json.dumps(asdict(certificate), indent=2) + "\n"
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent) as temporary:
        temporary.write(encoded)
        temporary.flush()
        try:
            os.link(temporary.name, destination)
        except FileExistsError as exc:
            raise FileExistsError(f"certificate path appeared during discovery: {destination}") from exc


DEFAULT_ENDPOINTS = (4, 2)  # unit buckets at the head and at the tail of the horizon


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="compact graph, kernel_lift graph or native tape JSON")
    parser.add_argument(
        "--project-valu-shift", action="store_true", help="allow eligible VALUs to issue on eight simultaneous ALUs"
    )
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--advance", type=int, help="maximum ticks earlier than the original issue")
    parser.add_argument("--delay", type=int, help="maximum ticks later than the original issue")
    parser.add_argument("--endpoints", type=int, nargs=2, metavar=("HEAD", "TAIL"), default=DEFAULT_ENDPOINTS)
    parser.add_argument("--interior-width", type=int, help="maximum width of an interior bucket")
    parser.add_argument("--deterministic-time", type=float, default=32.0)
    parser.add_argument(
        "--certificate", type=Path, help="write a verified certificate to a new path for the independent checker"
    )
    args = parser.parse_args()
    try:
        if args.certificate is not None:
            require_new_output(args.input, args.certificate)
        raw = args.input.read_bytes()
        data = json.loads(raw)
        graph = Graph.from_json(data, project_valu_shift=args.project_valu_shift)
        ends = interval_ends(args.horizon, *args.endpoints, args.interior_width)
        calendar = build_bucket_calendar(graph, args.horizon, ends, advance=args.advance, delay=args.delay)
        result = discover(graph, calendar, args.deterministic_time)
        report = {
            "status": result.verification.status if result.verification is not None else "unresolved",
            "input_sha256": hashlib.sha256(raw).hexdigest(),
            "bucket_ends": ends,
            "advance": args.advance,
            "delay": args.delay,
            "horizon": args.horizon,
            "project_valu_shift": calendar.scope.project_valu_shift,
            "pooled_capacity_rows": len(calendar.capacities),
            "thresholds": len(calendar.thresholds),
            "deterministic_budget": args.deterministic_time,
            **asdict(result),
        }
        if "instrs" in data:
            report.update(tape_sha256=tape_key(data["instrs"]), header_words=[7, 8])
        report["certificate_file"] = None
        if result.certificate is not None and args.certificate is not None:
            write_certificate(args.certificate, result.certificate)
            report["certificate_file"] = str(args.certificate)
    except (OSError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if result.certificate is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
