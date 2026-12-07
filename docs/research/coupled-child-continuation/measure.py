"""Measure ordinary record arms with shared child and continuation routing."""

import argparse
from collections import Counter
import json
import re
from hashlib import sha256
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_coupled_child_continuation import coupled_records
from tests.test_packet_records import _options, _replay
from verification.kernel_dataflow import check, format_report


def workload(name, route, separate):
    if name in ("raw", "anchored"):
        use_raw = name == "raw"
        options = _options(3, 96 if use_raw else 176)
        packets = coupled_records(use_raw, list(range(route)))
        if separate and route:
            packets[0]["anchor_banks"][0]["child_offset"] = 24
        return options, packets, 5
    options = _options(5, 256) | {
        "forest_height": 10,
        "rounds": 16,
        "greedy_barriers": "none",
        "greedy_groups_in_flight": 24,
        "greedy_stagger_cycles": 9,
        "greedy_justify": 6,
        "greedy_split_shift": True,
        "pressure_inflation_threshold": 0.95,
        "greedy_alu_priority": "native-first",
    }
    # Distinct bank offsets are shared by cohorts, with the child and
    # continuation for a group observing the same physical bank in sequence.
    bank_count = 5 if separate else 8
    stride = 48 if separate else 24
    banks = [
        {"offset": stride * bank, "users": list(range(bank, route, bank_count))}
        for bank in range(min(bank_count, route))
    ]
    if separate:
        for bank in banks:
            bank["child_offset"] = bank["offset"] + 24
    if name == "full-packets":
        options |= {
            "merge_hash_stages": True,
            "select_bit_source": "path",
            "index_early_terms": "final",
            "reassociate_gather_xor": True,
            "transform": ["coalesce-loads", "pure-cse", "vector-constants", "hash-tail-fold", "header-read"],
        }
    records = [{"depth": 3, "offset": 224, "fields": [2, 0, 1]}] if name == "full-packets" else []
    return (
        options,
        records
        + [
            {
                "depth": 5,
                "offset": 0,
                "fields": [6, 0, 1],
                "stride": 7,
                "anchor": {
                    "field": 2,
                    "target_depth": 7,
                    "raw_tree": True,
                    "per_descendant": True,
                    "coupled_child": True,
                },
                "anchor_banks": banks,
            }
        ],
        7,
    )


def measure(name, route, dt, directory, separate, views):
    options, packets, path_depth = workload(name, route, separate)
    if views:
        for packet in packets:
            for bank in packet.get("anchor_banks", []):
                bank["demanded_views"] = True
    if dt:
        options |= {
            "use_greedy": False,
            "cpsat_workers": 1,
            "cpsat_random_seed": 0,
            "cpsat_objective": "makespan",
            "force_zero_gap": True,
            "cpsat_deterministic_time": dt,
        }
    directory.mkdir(parents=True, exist_ok=True)
    schedule = directory / "ssa.json"
    args = args_to_build_kwargs(**options, packet_records=packets, output_json=str(schedule), liveness_detail="none")
    tape, stats = build_tick_tock_kernel_ssa(**(args | {"verbose": True}))
    assert not stats["budget_exceeded"]
    _replay(tape, options, path_depth=path_depth)
    graph = json.loads(schedule.read_bytes())
    physical = check(tape, graph)
    assert physical.ok, format_report(physical)
    counts = Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)
    result = {
        "workload": name,
        "routed": route,
        "separate": separate,
        "demanded_views": views,
        "cycles": len(tape),
        "tape_sha256": sha256(json.dumps(tape, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "engines": dict(counts),
        "arithmetic": counts["alu"] + 8 * counts["valu"],
        "scratch": stats["peak_live"],
        "solver": {
            key: stats.get(key)
            for key in ("cpsat_status", "cpsat_stop", "cpsat_deterministic_time", "cpsat_issue_hint")
        },
    }
    print(json.dumps(result), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=("raw", "anchored", "full", "full-packets"))
    parser.add_argument("arm", choices=("original", "forced", "open"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--routed", type=int, default=2)
    parser.add_argument("--deterministic", type=float, default=0)
    parser.add_argument("--separate", action="store_true")
    parser.add_argument("--views", action="store_true")
    args = parser.parse_args()
    if args.arm == "open":
        if args.deterministic <= 0:
            parser.error("open portfolio needs a positive combined deterministic budget")
        # The compiler has separate memory graphs. Compare a two-member
        # portfolio at the same total budget as either fixed solo arm.
        members = []
        for routes in (0, args.routed):
            try:
                members.append(
                    measure(
                        args.workload,
                        routes,
                        args.deterministic / 2,
                        args.directory / str(routes),
                        args.separate,
                        args.views,
                    )
                )
            except RuntimeError as error:
                exhausted = re.search(
                    r"\(Unknown, deterministic budget, ([0-9.]+) deterministic time consumed\)", str(error)
                )
                if exhausted is None:
                    raise
                print(
                    json.dumps(
                        {
                            "workload": args.workload,
                            "routed": routes,
                            "cycles": None,
                            "solver": {
                                "cpsat_status": "Unknown",
                                "cpsat_stop": "deterministic budget",
                                "cpsat_deterministic_time": float(exhausted[1]),
                            },
                        }
                    ),
                    flush=True,
                )
        print(json.dumps({"portfolio_winner": min(members, key=lambda result: result["cycles"], default=None)}))
    else:
        measure(
            args.workload,
            0 if args.arm == "original" else args.routed,
            args.deterministic,
            args.directory,
            args.separate,
            args.views,
        )


if __name__ == "__main__":
    main()
