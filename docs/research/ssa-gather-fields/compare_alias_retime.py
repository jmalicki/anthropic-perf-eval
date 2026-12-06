"""Fixed physical original/fused retiming; writes only compact receipts."""

import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import scripts.research

if os.environ.get("RETIMING_RESEARCH_PATH"):
    scripts.research.__path__.append(os.environ["RETIMING_RESEARCH_PATH"])
from fused_comparison import measure, read_source, route
from retiming_control import choose_hint, conservative_graph, digest, operations
from route_replay import check, local, run, upstream
from scripts.kernel_lift import CAP, check_schedule
from scripts.reschedule_kernel import cpsat, emit


def check_same_tick_war(graph, alias_mode=False):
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
                        check(
                            graph.edges.get((r, w), -1) >= 0,
                            "missing same-tick scratch WAR",
                        )
                        scratch_pairs.add((r, w))
        if stores and not alias_mode:
            first = stores[0]
            for load in loads:
                check(
                    graph.memory.get((load, first), -1) >= 0,
                    "missing same-tick load/store WAR",
                )
                for store in stores[1:]:
                    check(
                        graph.memory.get((first, store), -1) >= 0,
                        "store-group equality missing",
                    )
                    check(
                        graph.memory.get((store, first), -1) >= 0,
                        "store-group reverse equality missing",
                    )
                memory_pairs += len(stores)
    return {
        "scratch_pairs": len(scratch_pairs),
        "memory_pairs": None if alias_mode else memory_pairs,
    }


def replay(original, source, output):
    check(
        operations(source) == operations(output),
        "retiming changed the instruction multiset",
    )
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
            check(
                actual[: memory[5]] == native[: memory[5]] == memory[: memory[5]],
                "header/tree mismatch",
            )
            check(actual[values:] == native[values:], "Values or trailing memory mismatch")
            expected = memory[:]
            for _ in abi.reference_kernel2(expected, {}):
                pass
            check(
                actual[values : values + 256] == expected[values : values + 256],
                "reference Values mismatch",
            )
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
    archive, report_path, out = map(Path, sys.argv[1:4])
    selected = sys.argv[4] if len(sys.argv) > 4 else "all"
    memory_mode = sys.argv[5] if len(sys.argv) > 5 else "conservative"
    check(
        memory_mode in {"conservative", "alias", "alias-stable-stores", "alias-store-frontier"}, "invalid memory mode"
    )
    alias_mode = memory_mode != "conservative"
    frontier = memory_mode == "alias-store-frontier"
    stable_stores = frontier or memory_mode == "alias-stable-stores"
    budget = float(sys.argv[6]) if len(sys.argv) > 6 else 4.0
    check(selected in {"all", "original", "direct", "banked"}, "invalid arm")
    tape, ssa = read_source(archive)
    report = json.loads(report_path.read_bytes())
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
                    {
                        "arm": label,
                        "source_replay": measure(tape, source, points, fold_suffix=True),
                        "peak": peak,
                    }
                ),
                flush=True,
            )
        if alias_mode:
            from alias_retime import audit_graph, make_graph

            graph, traces = make_graph(source, stable_store_slots=stable_stores, frontier=frontier)
            if stable_stores:
                audit_graph(graph, traces, stable_store_slots=True, frontier=frontier)
            stores = len({op.cycle for op in graph.ops if op.engine == "store"})
        else:
            graph, stores = conservative_graph(source)
        original = [op.cycle for op in graph.ops]
        hint, greedy = choose_hint(graph, original)
        war = check_same_tick_war(graph, alias_mode)
        schedule, shifted, info = cpsat(
            graph,
            hint,
            budget,
            240,
            workers=1,
            log=False,
            seed=0,
            record_first_incumbent=True,
        )
        check(not shifted, "retimer changed engine encodings")
        ticks = schedule if schedule is not None else hint
        check(not check_schedule(graph, ticks), "retimed schedule violates graph")
        emitted = emit(graph, ticks, preserve_empty_ticks=True)
        counts = Counter(op.engine for op in graph.ops)
        row = {
            "arm": label,
            "budget": budget,
            "memory_mode": "two-ABI-footprint" if memory_mode == "alias" else memory_mode,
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
