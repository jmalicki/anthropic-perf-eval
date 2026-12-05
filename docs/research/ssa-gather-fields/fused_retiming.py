"""Fixed physical original/fused retiming; writes only compact receipts."""

from collections import Counter, defaultdict
import json
from pathlib import Path
import argparse
import random

from fused_comparison import measure, read_source, route
from retiming_control import choose_hint, conservative_graph, digest, operations
from route_replay import check, local, run, upstream
from scripts.kernel_lift import CAP, check_schedule
from scripts.reschedule_kernel import cpsat, emit


def check_same_tick_war(graph):
    by_tick = defaultdict(list)
    for op in graph.ops:
        by_tick[op.cycle].append(op)
    scratch_pairs = set()
    memory_pairs = 0
    for group in by_tick.values():
        readers, writers = defaultdict(set), defaultdict(set)
        loads, stores = [], []
        for op in group:
            for word in op.reads:
                readers[word].add(op.index)
            for word in op.writes:
                writers[word].add(op.index)
            if op.engine == "store":
                stores.append(op.index)
            elif op.engine == "load" and op.slot[0] != "const":
                loads.append(op.index)
        for word in readers.keys() & writers.keys():
            for r in readers[word]:
                for w in writers[word]:
                    if r != w:
                        check(graph.edges.get((r, w), -1) >= 0, "missing same-tick scratch WAR")
                        scratch_pairs.add((r, w))
        if stores:
            first = stores[0]
            for load in loads:
                check(graph.memory.get((load, first), -1) >= 0, "missing same-tick load/store WAR")
                for store in stores[1:]:
                    check(graph.memory.get((first, store), -1) >= 0, "store-group equality missing")
                    check(graph.memory.get((store, first), -1) >= 0, "store-group reverse equality missing")
                memory_pairs += len(stores)
    return {"scratch_pairs": len(scratch_pairs), "memory_pairs": memory_pairs}


def replay(original, source, output):
    check(operations(source) == operations(output), "retiming changed the instruction multiset")
    receipts = []
    for abi in (upstream, local):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inputs = abi.Input.generate(tree, 256, 16)
            memory = abi.build_mem_image(tree, inputs)
            src, _, _ = run(abi, source, memory, {})
            actual, _, cycles = run(abi, output, memory, {})
            native, _, _ = run(abi, original, memory, {})
            check(actual == src, "retimed memory differs from source arm")
            values = memory[6]
            check(actual[: memory[5]] == native[: memory[5]] == memory[: memory[5]], "header/tree mismatch")
            check(actual[values:] == native[values:], "Values or trailing memory mismatch")
            expected = memory[:]
            for _ in abi.reference_kernel2(expected, {}):
                pass
            check(actual[values : values + 256] == expected[values : values + 256], "reference Values mismatch")
            receipts.append(
                {
                    "header": memory[4],
                    "seed": seed,
                    "cycles": cycles,
                    "different_index_words": sum(
                        a != b for a, b in zip(native[memory[5] : values], actual[memory[5] : values])
                    ),
                }
            )
    return receipts


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("report", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--arm", choices=("all", "original", "direct", "banked"), default="all")
    args = p.parse_args()
    archive, report_path, out, selected = args.archive, args.report, args.output, args.arm
    check(not out.exists() and not out.is_symlink(), "output must be a new file")
    tape, ssa = read_source(archive)
    report = json.loads(report_path.read_bytes())
    check(report.get("direct_d5") is True, "the direct-D5 producer receipt is required")
    rows = []
    for label in ("original", "direct", "banked"):
        if selected not in ("all", label):
            continue
        if label == "original":
            source = tape
        else:
            source, points, peak = route(tape, ssa, report, fold_suffix=True, bank=label == "banked")
            print(
                json.dumps(
                    {"arm": label, "source_replay": measure(tape, source, points, fold_suffix=True), "peak": peak}
                ),
                flush=True,
            )
        graph, stores = conservative_graph(source)
        original = [op.cycle for op in graph.ops]
        hint, greedy = choose_hint(graph, original)
        war = check_same_tick_war(graph)
        schedule, shifted, info = cpsat(
            graph, hint, 4.0, 240, workers=1, log=False, seed=0, record_first_incumbent=True
        )
        check(not info.get("hit_wall_clock"), "incomplete at deterministic time %s" % info.get("deterministic_time"))
        info.pop("wall_seconds", None)
        check(not shifted, "retimer changed engine encodings")
        ticks = schedule if schedule is not None else hint
        check(not check_schedule(graph, ticks), "retimed schedule violates graph")
        emitted = emit(graph, ticks, preserve_empty_ticks=True)
        counts = Counter(op.engine for op in graph.ops)
        row = {
            "arm": label,
            "source_sha256": digest(source),
            "ticks_sha256": digest(ticks),
            "tape_sha256": digest(emitted),
            "source_ticks": max(original) + 1,
            "greedy_ticks": greedy,
            "hint_ticks": max(hint) + 1,
            "physical_ticks": len(emitted),
            "ops": graph.n,
            "edges": len(graph.edges),
            "store_groups": stores,
            "counts": dict(counts),
            "resource_floor": max((counts[e] + cap - 1) // cap for e, cap in CAP.items()),
            "same_tick_war": war,
            "solve": info,
            "replay": replay(tape, source, emitted),
        }
        rows.append(row)
        print(json.dumps(row), flush=True)
    with out.open("x") as f:
        json.dump(rows, f, indent=2)


if __name__ == "__main__":
    main()
