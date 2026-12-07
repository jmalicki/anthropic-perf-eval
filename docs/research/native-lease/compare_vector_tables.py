"""Materialize and compare both native restored-vector packet placements."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _replay
from tests.test_tree_resident_records import full_restored_record_options, restored_record_options
from verification.kernel_dataflow import check, format_report


def run(output, offset, *, reduced, full, late_stage=False, greedy=False):
    budget = 2.0 if reduced else 1.0
    fixture = (
        full_restored_record_options(offset, late_stage=late_stage) if full else restored_record_options(False, offset)
    )
    options = fixture | {
        "use_greedy": greedy,
        "cpsat_deterministic_time": budget,
        "cpsat_workers": 1,
        "cpsat_random_seed": 0,
        "cpsat_objective": "makespan",
        "force_zero_gap": True,
    }
    if reduced:
        options.update(
            forest_height=6,
            batch_size=16,
            rounds=5,
            packet_records=options["packet_records"][:1],
            packet_address_reuse_prefix=None,
            packet_strided_selects=[[4, 0, 2], [4, 1, 2]],
            greedy_groups_in_flight=2,
        )
    arm = f"{'late' if late_stage else 'early'}-tree-{offset}" if full else f"tree-{offset}"
    schedule = output / f"{arm}.json"
    kwargs = args_to_build_kwargs(output_json=str(schedule), **options)
    try:
        instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    except RuntimeError as exc:
        match = re.fullmatch(
            r"SSA CP-SAT build failed: CP-SAT scheduling failed "
            r"\(Unknown, deterministic budget, ([0-9.eE+-]+) deterministic time consumed\)",
            str(exc),
        )
        if greedy or match is None:
            raise
        return {
            "arm": arm,
            "tree_offset": offset,
            "budget": budget,
            "cycles": None,
            "lb_cycles": None,
            "cpsat_status": "Unknown",
            "cpsat_stop": "deterministic budget",
            "cpsat_deterministic_time": float(match[1]),
        }
    if stats.get("budget_exceeded"):
        raise RuntimeError(f"compiler scratch budget exceeded at Tree+{offset}")
    report = check(instructions, json.loads(schedule.read_bytes()))
    if not report.ok:
        raise RuntimeError(format_report(report))
    _replay(instructions, options, path_depth=4 if reduced else 8)
    counts = Counter()
    for bundle in instructions:
        counts.update({engine: len(slots) for engine, slots in bundle.items()})
    return {
        "arm": arm,
        "tree_offset": offset,
        "budget": 0 if greedy else budget,
        "engine_counts": dict(counts),
        **{
            key: stats.get(key)
            for key in (
                "cycles",
                "lb_cycles",
                "cpsat_status",
                "cpsat_stop",
                "cpsat_deterministic_time",
            )
        },
    }


def full_arms(output):
    """Probe both setup orders, then represent each late-stage interval."""
    graphs = []
    for late in (False, True):
        path = output / f"source-{'late' if late else 'early'}.json"
        kwargs = args_to_build_kwargs(**full_restored_record_options(7, late_stage=late), output_json=str(path))
        build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
        graphs.append(json.loads(path.read_bytes()))
    early, late = graphs
    [placement] = late["restored_packet_placement_windows"]
    constants = {
        op["srcs"][0]["Imm"]
        for op in late["ssa_ops"]
        if op["opcode"] in ("const", "const_choice") and op["id"] < placement["first_stage_id"]
    }
    block_deltas = range(0, placement["staged_words"], 8)
    cache_starts = {constant - delta for constant in constants for delta in block_deltas}
    representatives = set()
    for first, end in placement["starts"]:
        middle = (first + end - 1) / 2
        choices = {start for start in cache_starts if first <= start < end}
        choices.add(int(middle))
        best = min(
            choices,
            key=lambda start: (
                -sum(start + delta in constants for delta in block_deltas),
                abs(start - middle),
                start,
            ),
        )
        representatives.update((first, best, end - 1))
    census = {
        "early": early["restored_packet_placement_windows"],
        "late": late["restored_packet_placement_windows"],
    }
    source = placement["source"]
    return [(source, False), (source, True), *((start, True) for start in sorted(representatives))], census


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    shape = parser.add_mutually_exclusive_group()
    shape.add_argument("--reduced", action="store_true")
    shape.add_argument("--full", action="store_true")
    parser.add_argument(
        "--greedy", action="store_true", help="compare stock native Greedy schedules without a CP-SAT budget"
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    arms, census = (
        full_arms(args.output)
        if args.full
        else (
            [(7, False), (80 if args.reduced else 600, False)],
            None,
        )
    )
    costs = [
        run(args.output, offset, reduced=args.reduced, full=args.full, late_stage=late, greedy=args.greedy)
        for offset, late in arms
    ]
    completed = [
        row
        for row in costs
        if row["cycles"] is not None and (args.greedy or row["cpsat_stop"] in ("deterministic budget", "proved"))
    ]
    selected = min(completed, key=lambda row: row["cycles"]) if len(completed) == len(costs) else None
    times = [row["cpsat_deterministic_time"] for row in costs]
    print(
        json.dumps(
            {
                "arms": costs,
                "census": census,
                "selected": None if selected is None else selected["tree_offset"],
                "selected_arm": None if selected is None else selected["arm"],
                "total_budget": sum(row["budget"] for row in costs),
                "total_consumed": None if None in times else sum(times),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
