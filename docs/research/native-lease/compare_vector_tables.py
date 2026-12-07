"""Materialize and compare both native restored-vector packet placements."""

import argparse
import json
from collections import Counter
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _replay
from tests.test_tree_resident_records import restored_record_options
from verification.kernel_dataflow import check, format_report


def run(output, offset, *, reduced):
    budget = 2.0 if reduced else 1.0
    options = restored_record_options(False, offset) | {
        "use_greedy": False,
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
    schedule = output / f"tree-{offset}.json"
    kwargs = args_to_build_kwargs(output_json=str(schedule), **options)
    instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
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
        "tree_offset": offset,
        "budget": budget,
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reduced", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    costs = [run(args.output, offset, reduced=args.reduced) for offset in (7, 80 if args.reduced else 600)]
    completed = [row for row in costs if row["cpsat_stop"] in ("deterministic budget", "proved")]
    selected = min(completed, key=lambda row: (row["cycles"], row["tree_offset"])) if len(completed) == 2 else None
    times = [row["cpsat_deterministic_time"] for row in costs]
    print(
        json.dumps(
            {
                "arms": costs,
                "selected": None if selected is None else selected["tree_offset"],
                "total_budget": sum(row["budget"] for row in costs),
                "total_consumed": None if None in times else sum(times),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
