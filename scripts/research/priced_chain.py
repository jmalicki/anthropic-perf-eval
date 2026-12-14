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
   fits the exact FLOW calendar and overflows only fixed rows of other engines yields a
   requirement: retire that many issues of that engine at that tick. The covers are re-solved
   under the first such requirement they can meet (packages in discovery order) and select
   recovery runs again. This is a Benders-style loop with the exact repair check as oracle.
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
import json
import math
from pathlib import Path

from scripts.research import (
    header_vector_materialization,
    inverse_affine_flow,
    pooled_physical_record,
    priced_port_materialization,
    startup_port_exchange,
)
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.discover_retiming_prices import discover
from scripts.research.retiming_calendar import build_bucket_calendar, interval_ends
from scripts.research.retiming_price_certificate import Graph
from scripts.research.window_lanes import window_lanes

ENDPOINTS = (4, 2)  # discover_retiming_prices defaults: head and tail bucket counts


def certificate_for(tape, deterministic_time):
    """A checked price certificate excluding one cycle less than the tape, or None, and a report."""
    horizon = len(tape["instrs"]) - 1
    graph = Graph.from_json(tape, project_valu_shift=True)
    calendar = build_bucket_calendar(graph, horizon, interval_ends(horizon, *ENDPOINTS, None))
    found = discover(graph, calendar, deterministic_time)
    verification = found.verification
    report = {
        "horizon": horizon,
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


def select_and_recover(tape, step_budget, cut_limit):
    """Header-vector covers and inverse-affine recovery under derived capacity requirements."""
    required: list[tuple[str, int, int]] = []
    tried = []
    while True:
        covers, cover_report = header_vector_materialization.materialize(
            tape, deterministic_time=step_budget, required=tuple(required)
        )
        recovered, recovery = inverse_affine_flow.discover(covers)
        tried.append(
            {
                "required": [list(row) for row in required],
                "removed_arithmetic_lanes": recovery["removed_arithmetic_lanes"],
            }
        )
        if recovery["removed_arithmetic_lanes"] > 0 or len(tried) > cut_limit:
            return covers, cover_report, recovered, recovery, tried
        for package in inverse_affine_flow.blocked(covers):
            rows = [(engine, tick, excess) for tick, engine, excess in package["overflow"]]
            candidate = sorted(set(required) | set(rows))
            if candidate == sorted(required) or any(t["required"] == [list(r) for r in candidate] for t in tried):
                continue
            try:
                header_vector_materialization.materialize(
                    tape, deterministic_time=step_budget, required=tuple(candidate)
                )
            except ValueError:
                continue
            required = candidate
            break
        else:
            return covers, cover_report, recovered, recovery, tried


def run(source, out_dir: Path, *, price_budget=32.0, step_budget=2.0, cut_limit=8, pooled=True) -> dict:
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
    certificate, price_report = certificate_for(source, price_budget)
    report = {"prices": price_report, "stages": stages}
    if certificate is None:
        report["status"] = "no_certificate"
        (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        return report
    (out_dir / "certificate.json").write_text(json.dumps(price_report["certificate"], indent=2) + "\n")
    prices = certificate.prices
    shift = certificate.project_valu_shift

    tape, ports = priced_port_materialization.select(source, prices, step_budget, project_valu_shift=shift)
    tape, uniform = priced_port_materialization.early_uniform(tape, prices)
    keep("c1", tape, removed_issues=ports.get("removed_issues"), early_uniform=bool(uniform))
    tape, exchange = startup_port_exchange.exchange(tape, [asdict(price) for price in prices])
    keep("c2", tape, exchanged=bool(exchange))
    tape, ports = priced_port_materialization.select(tape, prices, step_budget, project_valu_shift=shift)
    keep("c3", tape, removed_issues=ports.get("removed_issues"))

    covers, cover_report, tape, recovery, attempts = select_and_recover(tape, step_budget, cut_limit)
    keep("c4", covers, removed=len(cover_report.get("removed", ())), required=cover_report.get("required", []))
    keep("c5", tape, removed_arithmetic_lanes=recovery["removed_arithmetic_lanes"], attempts=attempts)
    tape, scalar = header_vector_materialization.materialize(tape, engine="alu", deterministic_time=step_budget)
    keep("c6", tape, removed=len(scalar.get("removed", ())))

    if pooled:
        receipt = pooled_physical_record.record(tape, out_dir / "pooled")
        report["pooled"] = {
            key: receipt[key] for key in ("cycles", "ordered_sha256", "peak_live_words", "synchronous_shifts")
        }
        report["cycles"] = receipt["cycles"]
    report["status"] = "done"
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="physical kernel JSON (optionally gzipped)")
    parser.add_argument("--out-dir", type=Path, required=True, help="new directory for stage tapes and the report")
    parser.add_argument("--price-deterministic-time", type=float, default=32.0)
    parser.add_argument("--step-deterministic-time", type=float, default=2.0)
    parser.add_argument("--cut-limit", type=int, default=8, help="most capacity cuts tried before giving up")
    parser.add_argument("--no-pooled", action="store_true", help="stop before pooled reallocation")
    args = parser.parse_args()
    try:
        report = run(
            read_json(args.source),
            args.out_dir,
            price_budget=args.price_deterministic_time,
            step_budget=args.step_deterministic_time,
            cut_limit=args.cut_limit,
            pooled=not args.no_pooled,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=1), flush=True)


if __name__ == "__main__":
    main()
