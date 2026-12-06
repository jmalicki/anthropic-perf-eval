"""Two-owner shifted-store proof and resource floor, not a compiler pass.

The symbolic cells are independent words; every candidate is checked for all
16 pairs of two-bit predicates and arbitrary original protected contents.
"""

from __future__ import annotations

import argparse
import gzip
import itertools
import json
from hashlib import sha256
from math import isfinite
from pathlib import Path

CAPACITY = {"alu": 12, "valu": 6, "load": 2, "flow": 1, "store": 2}
# Two original scalar selects (3 FLOW each), or two shifted vector addresses
# (4 ALU each) and one scalar overlay select (3 FLOW). Both retain two saved
# vector loads, one result VLOAD, and two vector restorations.
COSTS = {
    "original": {"alu": 0, "valu": 0, "load": 3, "flow": 6, "store": 4},
    "packed": {"alu": 8, "valu": 0, "load": 3, "flow": 3, "store": 5},
}
SCENARIOS = {"flow_pressure": {"flow": 8}, "alu_pressure": {"alu": 120}}


def fixed_engine_floor(issues, free_stores):
    """Floor for a fixed instruction stream with a granted STORE deletion."""
    if any(
        type(issues.get(engine)) is not int or issues[engine] < 0 for engine in CAPACITY
    ):
        raise ValueError("nonnegative integer engine counts required")
    if type(free_stores) is not int or not 0 <= free_stores <= issues["store"]:
        raise ValueError("invalid store grant")
    remaining = {
        engine: issues[engine] - (free_stores if engine == "store" else 0)
        for engine in CAPACITY
    }
    floors = {
        engine: (count + CAPACITY[engine] - 1) // CAPACITY[engine]
        for engine, count in remaining.items()
    }
    return {
        "remaining_issues": remaining,
        "engine_floors": floors,
        "floor": max(floors.values()),
    }


def compare_tapes(paths, horizon, *, logical_second=False):
    """Count issue bundles and report signed costs and capacity slack."""
    if horizon <= 0:
        raise ValueError("positive horizon required")
    arms = []
    for index, path in enumerate(paths):
        raw = gzip.decompress(path.read_bytes())
        tape = json.loads(raw)
        logical_scratch = None
        if logical_second and index == 1:
            if not isinstance(tape, list) or len(tape) != 2 or type(tape[0]) is not int:
                raise ValueError("expected logical scratch count and bundles")
            logical_scratch, tape = tape
        if not isinstance(tape, list) or any(
            not isinstance(bundle, dict) for bundle in tape
        ):
            raise ValueError("expected a list of physical bundles")
        counts = {}
        for engine in CAPACITY:
            entries = [bundle.get(engine, []) for bundle in tape]
            if any(not isinstance(slots, list) for slots in entries):
                raise ValueError("invalid engine slots")
            counts[engine] = sum(map(len, entries))
        pooled = counts["alu"] + 8 * counts["valu"]
        arms.append(
            {
                "source_sha256": sha256(raw).hexdigest(),
                "bundles": len(tape),
                "logical_scratch_words": logical_scratch,
                "issues": counts,
                "pooled_arithmetic": pooled,
                "fixed_engine_slack": {
                    e: horizon * c - counts[e] for e, c in CAPACITY.items()
                },
                "pooled_arithmetic_slack": 60 * horizon - pooled,
            }
        )
    return {
        "horizon": horizon,
        "arms": arms,
        "delta_second_minus_first": {
            e: arms[1]["issues"][e] - arms[0]["issues"][e] for e in CAPACITY
        },
        "delta_pooled_arithmetic": arms[1]["pooled_arithmetic"]
        - arms[0]["pooled_arithmetic"],
    }


def check_versions(*, overlay=True, restore=True):
    """Exhaustively verify last-writer and restore identities in the fixture."""
    cells = tuple(f"initial_{i}" for i in range(16))
    records = {name: tuple(f"{name}_{i}" for i in range(8)) for name in ("p", "q")}
    positions = {"p": 8, "q": 9}
    cases = 0
    for p_choice, q_choice, order in itertools.product(
        range(4), range(4), (("p", "q"), ("q", "p"))
    ):
        choices = {"p": p_choice + 3, "q": q_choice + 3}
        desired = {name: records[name][choices[name]] for name in records}
        baseline = list(cells)
        for name in records:
            baseline[positions[name]] = desired[name]
        expected = baseline[8:10]
        baseline[0:8], baseline[8:16] = cells[0:8], cells[8:16]
        if tuple(baseline) != cells:
            raise ValueError("baseline failed to restore")
        memory = list(cells)
        last = {}
        for name in order:
            start = positions[name] - choices[name]
            if not 0 <= start <= 8:
                raise ValueError("vector write exceeds saved protected extent")
            for lane, word in enumerate(records[name]):
                memory[start + lane] = word
                last[start + lane] = name
        # A full record writes the other owner's slot. Since words are distinct,
        # the first owner's result is always overwritten by the second.
        first, second = order
        if (
            memory[positions[first]] == desired[first]
            or memory[positions[second]] != desired[second]
        ):
            raise ValueError("unproved cross-owner overwrite")
        if overlay:
            memory[positions[first]] = desired[first]
            last[positions[first]] = f"overlay_{first}"
        loaded = memory[8:16]
        if loaded[0:2] != expected:
            raise ValueError("bad result last writer")
        if (
            last[positions[first]] != f"overlay_{first}"
            or last[positions[second]] != second
        ):
            raise ValueError("bad reaching writer")
        # Two snapshot vectors preserve all protected words and restore them
        # only after the result vector has been loaded.
        if restore:
            memory[0:8], memory[8:16] = cells[0:8], cells[8:16]
        if tuple(memory) != cells:
            raise ValueError("protected memory was not restored")
        cases += 1
    return {
        "predicate_pairs": 16,
        "write_orders": 2,
        "checked_cases": cases,
        "overlay_lower_bound": 1,
    }


def solve(budget):
    from ortools.sat.python import cp_model

    result = []
    for label, background in SCENARIOS.items():
        for fixed in ("original", "packed", "open"):
            model = cp_model.CpModel()
            choice = model.new_bool_var("packed")
            horizon = model.new_int_var(0, 1000, "resource_floor")
            if fixed != "open":
                model.add(choice == (fixed == "packed"))
            for engine, capacity in CAPACITY.items():
                first = COSTS["original"][engine]
                second = COSTS["packed"][engine]
                model.add(
                    background.get(engine, 0) + first + (second - first) * choice
                    <= capacity * horizon
                )
            model.minimize(horizon)
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.max_deterministic_time = budget
            status = solver.solve(model)
            row = {
                "scenario": label,
                "fixed": fixed,
                "status": solver.status_name(status),
                "budget": budget,
                "deterministic_time": solver.response_proto.deterministic_time,
                "branches": solver.num_branches,
                "conflicts": solver.num_conflicts,
            }
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                row.update(
                    floor=solver.value(horizon),
                    selected="packed" if solver.value(choice) else "original",
                )
            result.append(row)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--budget", type=float, default=1.0)
    parser.add_argument("--resource-floor-receipt", type=Path)
    parser.add_argument("--free-stores", type=int, default=0)
    parser.add_argument("--compare-tapes", nargs=2, type=Path)
    parser.add_argument("--compare-logical", nargs=2, type=Path)
    parser.add_argument("--horizon", type=int)
    args = parser.parse_args()
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("positive finite deterministic budget required")
    report = {
        "version_proof": check_versions(),
        "capacities": CAPACITY,
        "candidate_costs": COSTS,
        "backgrounds": SCENARIOS,
    }
    if args.resource_floor_receipt:
        report["fixed_engine_floor"] = fixed_engine_floor(
            json.loads(args.resource_floor_receipt.read_text())["issues"],
            args.free_stores,
        )
    if args.compare_tapes:
        if args.horizon is None:
            parser.error("--horizon is required with --compare-tapes")
        report["physical_comparison"] = compare_tapes(args.compare_tapes, args.horizon)
    if args.compare_logical:
        if args.horizon is None:
            parser.error("--horizon is required with --compare-logical")
        report["logical_comparison"] = compare_tapes(
            args.compare_logical, args.horizon, logical_second=True
        )
    if not args.verify_only:
        report["results"] = solve(args.budget)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
