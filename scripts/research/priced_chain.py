"""Run the post-scheduling chain from a physical tape with no hand-picked arguments.

The recorded 881 -> 880 route (docs/research/packed-pooled-880, tests/test_880_pin.py) used an
archived price certificate (docs/research/881-constant-issue/target-880.json) and hand-picked
cover windows for the header-vector step (``--prefer flow 9 10 --prefer alu 15 16``). This
driver derives both:

1. Prices: an integer price certificate for the horizon one cycle shorter than the input, found
   by the bucket LP of ``discover_retiming_prices`` and accepted only if the independent checker
   (``retiming_price_certificate.verify``) reports ``capacity_infeasible``: the input's fixed
   graph cannot run in that horizon, so changing the graph is the only way to it. Without such a
   certificate the chain stops (status ``no_certificate``).
2. Priced port materialization (``priced_port_materialization.select`` then ``early_uniform``),
   the startup exchange, and priced port materialization again, all under those prices.
3. Header-vector covers and inverse-affine select recovery, coupled by capacity cuts: covers are
   chosen with the pass's own objective (retire as many issues as possible, then use as few new
   issues as possible). If no inverse-affine package then fits, each package that saves lanes,
   fits the exact FLOW calendar and overflows fixed-tick rows of non-FLOW engines yields a
   requirement per row: retire the issues the covers already retire there plus the excess
   (the excess is measured on the covers' tape). Rows only grow. The covers are re-solved under
   the first strengthened requirement they can meet (packages in discovery order) and select
   recovery runs again. This is a Benders-style loop with the exact repair check as oracle;
   if no attempt recovers a select, the first attempt (no requirement) is kept.
4. Header-scalar covers (the same pass on the ALU), default objective.
5. Pooled reallocation with memory edges lifted from the tape (``pooled_physical_record``).

Every rewriting step verifies its own output symbolically on both header layouts (as when run
alone); the pooled step replays the result against its source and samples 64 seeds per layout.
No step adds a new kind of rewrite, so no new proof obligation arises here.

Usage: ``uv run python -m scripts.research.priced_chain SOURCE --out-dir DIR``
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import subprocess

import ortools
from ortools.glop.parameters_pb2 import GlopParameters
from ortools.sat.sat_parameters_pb2 import SatParameters

from scripts.research import (
    header_vector_materialization,
    inverse_affine_flow,
    pooled_physical_record,
    priced_port_materialization,
    startup_port_exchange,
)
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.discover_retiming_prices import DEFAULT_ENDPOINTS, discover
from scripts.research.retiming_calendar import build_bucket_calendar, interval_ends
from scripts.research.retiming_price_certificate import Graph
from scripts.research.window_lanes import window_lanes


def certificate_for(tape, deterministic_time):
    """A checked price certificate excluding one cycle less than the tape, or None, and a report."""
    horizon = len(tape["instrs"]) - 1
    graph = Graph.from_json(tape, project_valu_shift=True)
    calendar = build_bucket_calendar(graph, horizon, interval_ends(horizon, *DEFAULT_ENDPOINTS, None))
    found = discover(graph, calendar, deterministic_time)
    verification = found.verification
    report = {
        "horizon": horizon,
        "scope": "fixed physical graph, both headers, synchronous VALU shift projection",
        "solver": "GLOP",
        "workers": 1,
        "random_seed": GlopParameters().random_seed,
        "deterministic_budget": deterministic_time,
        # pywraplp exposes the iteration count, but no consumed deterministic time.
        "deterministic_time": None,
        "lp_iterations": found.lp_iterations,
        "total_slack": found.total_slack,
        "solver_status": found.solver_status,
        "status": verification.status if verification is not None else "unresolved",
    }
    if verification is not None:
        report |= {
            "priced_capacity": verification.priced_capacity,
            "minimum_priced_work": verification.minimum_priced_work,
            "deficit": verification.deficit,
        }
    if found.certificate is None or report["status"] != "capacity_infeasible":
        return None, report
    report["certificate"] = asdict(found.certificate)
    return found.certificate, report


def strengthen(required, retired, overflow):
    """The requirement rows after a package overflows the covers tape, or None if nothing grows.

    `required` maps (engine, tick) to the issues the covers must retire there; `retired` lists
    the (tick, engine, slot) rows the current covers retire; `overflow` lists the package's
    (tick, engine, excess) rows measured on the covers tape. The covers tape already lacks the
    `k` issues the covers retire at a row, so the package fits that row only if at least
    `k + excess` are retired: that count replaces the row (a row only ever grows).
    """
    rows = dict(required)
    grown = False
    for tick, engine, excess in overflow:
        already = sum(1 for t, e, _ in retired if (t, e) == (tick, engine))
        need = already + excess
        if need > rows.get((engine, tick), 0):
            rows[engine, tick] = need
            grown = True
    return rows if grown else None


def as_rows(required):
    """Requirement rows in the (engine, tick, count) form `materialize` takes, sorted."""
    return tuple(sorted((engine, tick, count) for (engine, tick), count in required.items()))


def solve_stats(report):
    """Objective and bound refer to this pass's local objective, never to simulator cycles."""
    keys = ("status", "deterministic_time", "objective", "objective_bound")
    return {key: report[key] for key in keys if key in report}


def select_and_recover(tape, step_budget, cut_limit):
    """Header-vector covers and inverse-affine recovery under derived capacity requirements.

    Returns the first attempt (no requirement) when no attempt recovers a select, so a failed
    search never keeps covers chosen for a package that did not fit.
    """
    required: dict[tuple[str, int], int] = {}
    tried, first = [], None
    covers, cover_report = header_vector_materialization.materialize(tape, deterministic_time=step_budget)
    seen = set()
    while True:
        recovered, recovery = inverse_affine_flow.discover(covers)
        attempt = (covers, cover_report, recovered, recovery)
        first = first or attempt
        tried.append(
            {
                "required": [list(row) for row in as_rows(required)],
                "cover_solve": solve_stats(cover_report),
                "removed_arithmetic_lanes": recovery["removed_arithmetic_lanes"],
            }
        )
        if recovery["removed_arithmetic_lanes"] > 0:
            return (*attempt, tried)
        if len(tried) > cut_limit:
            return (*first, tried)
        retired = cover_report.get("removed", ())
        for package in inverse_affine_flow.blocked(covers):
            candidate = strengthen(required, retired, package["overflow"])
            if candidate is None or as_rows(candidate) in seen:
                continue
            rows = as_rows(candidate)
            seen.add(rows)
            try:
                covers, cover_report = header_vector_materialization.materialize(
                    tape, deterministic_time=step_budget, required=rows
                )
            except header_vector_materialization.RequiredRowsUnavailable as error:
                tried[-1].setdefault("rejected_covers", []).append(error.report)
                continue
            required = candidate
            break
        else:
            return (*first, tried)


def run(
    source, out_dir: Path, *, price_budget=32.0, step_budget=2.0, cut_limit=8, pooled=True, input_sha256=None
) -> dict:
    for name, budget in (("price", price_budget), ("step", step_budget)):
        if not math.isfinite(budget) or budget <= 0:
            raise ValueError(f"{name} deterministic budget must be finite and positive")
    if type(cut_limit) is not int or cut_limit < 0:
        raise ValueError("cut limit must be a non-negative integer")
    out_dir.mkdir(parents=True)
    stages = {}

    def keep(name, tape, **details):
        (out_dir / f"{name}.json").write_text(json.dumps(tape, separators=(",", ":")) + "\n")
        stages[name] = {
            "instruction_sha256": instruction_digest(tape["instrs"]),
            "rows": len(tape["instrs"]),
            "window_lanes": window_lanes(tape["instrs"])["window_lanes"],
            **details,
        }

    keep("c0", source)
    try:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    certificate, price_report = certificate_for(source, price_budget)
    report = {
        "source_revision": revision,
        "input_sha256": input_sha256,
        "ortools_version": ortools.__version__,
        "cp_sat": {
            "workers": 1,
            "random_seed": SatParameters().random_seed,
            "deterministic_budget_per_pass": step_budget,
        },
        "cut_limit": cut_limit,
        "pooled_requested": pooled,
        "prices": price_report,
        "stages": stages,
    }
    if certificate is None:
        report["status"] = "no_certificate"
        (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        return report
    (out_dir / "certificate.json").write_text(json.dumps(price_report["certificate"], indent=2) + "\n")
    prices = certificate.prices
    shift = certificate.project_valu_shift

    tape, ports = priced_port_materialization.select(source, prices, step_budget, project_valu_shift=shift)
    tape, uniform = priced_port_materialization.early_uniform(tape, prices)
    keep("c1", tape, removed_issues=ports.get("removed_issues"), early_uniform=bool(uniform), solve=solve_stats(ports))
    tape, exchange = startup_port_exchange.exchange(tape, [asdict(price) for price in prices])
    keep("c2", tape, exchanged=bool(exchange))
    tape, ports = priced_port_materialization.select(tape, prices, step_budget, project_valu_shift=shift)
    keep("c3", tape, removed_issues=ports.get("removed_issues"), solve=solve_stats(ports))

    covers, cover_report, tape, recovery, attempts = select_and_recover(tape, step_budget, cut_limit)
    # A chain without a recovered select is not the route this driver claims; later stages still
    # run (their tapes help diagnosis), but the report and the exit status say it failed.
    report["recovered"] = recovery["removed_arithmetic_lanes"] > 0
    keep("c4", covers, removed=len(cover_report.get("removed", ())), required=cover_report.get("required", []))
    keep("c5", tape, removed_arithmetic_lanes=recovery["removed_arithmetic_lanes"], attempts=attempts)
    if not report["recovered"]:
        # Preserve the failed recovery even if a later diagnostic pass raises or is interrupted.
        report["status"] = "recovery_failed"
        (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    tape, scalar = header_vector_materialization.materialize(tape, engine="alu", deterministic_time=step_budget)
    keep("c6", tape, removed=len(scalar.get("removed", ())), solve=solve_stats(scalar))

    if pooled:
        receipt = pooled_physical_record.record(tape, out_dir / "pooled")
        report["pooled"] = {
            key: receipt[key] for key in ("cycles", "ordered_sha256", "peak_live_words", "synchronous_shifts")
        }
        report["cycles"] = receipt["cycles"]
    report["status"] = "done" if report["recovered"] else "recovery_failed"
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="physical kernel JSON (optionally gzipped)")
    parser.add_argument("--out-dir", type=Path, required=True, help="new directory for stage tapes and the report")
    parser.add_argument("--price-deterministic-time", type=float, default=32.0)
    parser.add_argument("--step-deterministic-time", type=float, default=2.0)
    parser.add_argument("--cut-limit", type=int, default=8, help="most capacity cuts tried before giving up")
    parser.add_argument("--no-pooled", action="store_true", help="stop before pooled reallocation")
    args = parser.parse_args()
    try:
        raw = args.source.read_bytes()
        if args.source.suffix == ".gz":
            raw = gzip.decompress(raw)
        report = run(
            json.loads(raw),
            args.out_dir,
            input_sha256=hashlib.sha256(raw).hexdigest(),
            price_budget=args.price_deterministic_time,
            step_budget=args.step_deterministic_time,
            cut_limit=args.cut_limit,
            pooled=not args.no_pooled,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=1), flush=True)
    # Like discover_retiming_prices: no certificate is a failure to the caller.
    return 0 if report["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
