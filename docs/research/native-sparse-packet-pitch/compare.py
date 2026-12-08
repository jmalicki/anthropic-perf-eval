"""Compare native sparse packet carry with ordinary reconstructed ranks."""

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _replay
from tests.test_sparse_packet_pitch import sparse_packet_options
from tests.test_tree_resident_records import _replay_values
from verification.kernel_dataflow import check, format_report


def sources(op):
    return [f"v{operand['VReg']['id']}_{operand['VReg']['width'][0]}" for operand in op["srcs"] if "VReg" in operand]


def live_ranges(schedule, *, tree_target, carry):
    defs = {op["dest"]: op for op in schedule["ssa_ops"] if op.get("dest")}
    records = {f"v{v['id']}_{v['width'][0]}": v for v in schedule["vregs"]}
    address_owners = {
        f"v{lane}_s": f"v{vector}_v"
        for vector, lanes in schedule["vector_group_lanes"].items()
        if f"v{vector}_v" in defs
        for lane in lanes
    }
    addresses = defaultdict(dict)
    for op in schedule["ssa_ops"]:
        region = op.get("region") or {}
        if region.get("kind") != "tree_access:gather" or op["opcode"] != "vload":
            continue
        if region["round"] not in (3, 5, 7, 14):
            continue
        [scalar] = sources(op)
        vector = address_owners[scalar]
        assert addresses[region["round"]].setdefault(region["group"], vector) == vector

    def summarize(names):
        intervals = [records[name] for name in sorted(set(names))]
        spans = [entry["interval_end"] - entry["interval_start"] for entry in intervals]
        events = Counter()
        for entry in intervals:
            events[entry["interval_start"]] += entry["size_words"]
            events[entry["interval_end"]] -= entry["size_words"]
        peak = active = 0
        for position in sorted(events):
            active += events[position]
            peak = max(peak, active)
        return {
            "vectors": len(intervals),
            "min_cycles": min(spans),
            "max_cycles": max(spans),
            "word_cycles": sum(span * entry["size_words"] for span, entry in zip(spans, intervals, strict=True)),
            "peak_words": peak,
        }

    d3_ranks = [sources(defs[vector])[0] for vector in addresses[3].values()]
    d14_ranks = [sources(defs[vector])[0] for vector in addresses[14].values()]
    result = {
        "d3_rank": summarize(d3_ranks),
        "d14_rank": summarize(d14_ranks),
        "d5_pointer": summarize(addresses[5].values()),
    }
    if tree_target:
        if carry:
            for group, vector in addresses[7].items():
                inner = defs[sources(defs[vector])[2]]
                assert sources(inner)[0] == addresses[5][group]
        else:
            r7_ranks = [sources(defs[vector])[0] for vector in addresses[7].values()]
            r6_ranks = [sources(defs[name])[0] for name in r7_ranks]
            for name in r7_ranks + r6_ranks:
                assert defs[name]["source_info"]["phase"] == "branch"
            result["d7_rank"] = summarize(r7_ranks)
            result["d6_rank"] = summarize(r6_ranks)
    return result


def run(output, name, *, tree_target, pitch, carry, budget):
    options = sparse_packet_options(tree_target=tree_target, pitch=pitch, carry_r7=carry)
    options["liveness_detail"] = "full"
    if budget is not None:
        options.update(
            use_greedy=False,
            cpsat_deterministic_time=budget,
            cpsat_workers=1,
            cpsat_random_seed=0,
            cpsat_objective="makespan",
            force_zero_gap=True,
        )
    archive = output / f"{name}.json"
    kwargs = args_to_build_kwargs(**options, output_json=str(archive))
    try:
        instructions, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False, "export_error_json": False}))
    except RuntimeError as error:
        if budget is None:
            raise
        timeout = re.search(r"\(Unknown, deterministic budget, ([0-9.e+-]+) deterministic time consumed\)", str(error))
        if timeout is None:
            raise
        return {
            "arm": name,
            "cycles": None,
            "lb_cycles": None,
            "deterministic_time": float(timeout[1]),
            "stop": "unknown at deterministic budget",
        }
    assert not stats["budget_exceeded"]
    schedule = json.loads(archive.read_bytes())
    report = check(instructions, schedule)
    assert report.ok, format_report(report)
    if tree_target:
        _replay_values(instructions, options)
    else:
        _replay(instructions, options, path_depth=8)
    counts = Counter()
    for bundle in instructions:
        counts.update({engine: len(slots) for engine, slots in bundle.items()})
    return {
        "arm": name,
        "engines": dict(counts),
        "cycles": stats["cycles"],
        "lb_cycles": stats.get("lb_cycles"),
        "deterministic_time": stats.get("cpsat_deterministic_time"),
        "stop": stats.get("cpsat_stop"),
        "liveness": live_ranges(schedule, tree_target=tree_target, carry=carry),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--deterministic-time", type=float, help="native CP-SAT units per arm")
    parser.add_argument("--graded-only", action="store_true", help="compare the native Tree target arms")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    if not args.graded_only:
        for name, pitch in (("compact-frame", None), ("sparse-frame", 20)):
            print(
                json.dumps(
                    run(args.output, name, tree_target=False, pitch=pitch, carry=False, budget=args.deterministic_time)
                ),
                flush=True,
            )
    for name, carry in (("sparse-rank", False), ("sparse-carry", True)):
        print(
            json.dumps(run(args.output, name, tree_target=True, pitch=20, carry=carry, budget=args.deterministic_time)),
            flush=True,
        )


if __name__ == "__main__":
    main()
