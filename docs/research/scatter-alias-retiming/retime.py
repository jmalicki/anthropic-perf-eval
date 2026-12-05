"""Alias-aware fixed-physical retiming under the two-ABI source contract."""

import argparse
import gzip
import json
import random
import re
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

import problem
from alias_retime import audit_graph, memory_edges
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import CAP, Graph, check_schedule, scratch_edges
from scripts.reschedule_kernel import cpsat, emit, greedy
from scripts.research.frame_provenance import bundle_effect
from scripts.research.retiming_windows import verify_mandatory_window_proof
from source_frame import prove
from upstream.tests import frozen_problem
from verification.memory_alias import KOp

SOURCE = {
    "original": "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b",
    "scatter": "5d448e93f7f17d718306ad38642379f8426ec5a4e604f9843feb0c66ee7d0b88",
}


def check(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def compact(value):
    return json.dumps(value, separators=(",", ":")).encode()


def digest(value):
    return sha256(compact(value)).hexdigest()


def read_tape(path, expected):
    raw = path.read_bytes()
    data = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    tape = data["instrs"] if isinstance(data, dict) else data
    check(digest(tape) == expected, f"unexpected physical source {path}")
    return tape


def source_graph(tape, *, stable_store_slots=False, compact_store_frontier=False):
    ops = []
    by_tick = defaultdict(list)
    for tick, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            check(engine in CAP and len(slots) <= CAP[engine], "unsupported engine or issue overflow")
            for slot in slots:
                writes, reads = slot_effects(engine, slot)
                w = [i for base, width in writes for i in range(base, base + width)]
                r = [i for base, width in reads for i in range(base, base + width)]
                check(all(0 <= word < problem.SCRATCH_SIZE for word in w + r), "scratch address out of range")
                op = KOp(len(ops), tick, engine, slot, r, w)
                ops.append(op)
                if engine == "store" or (engine == "load" and slot[0] != "const"):
                    by_tick[tick].append(op)
    traces = []
    certificates = []
    for header in (7, 8):
        precise = {}
        group_accesses = []

        def observe(tick, scratch, memory):
            for op in by_tick.get(tick, ()):
                event = bundle_effect({op.engine: [op.slot]}, scratch, memory, tick=tick)
                precise[op.index] = (event.reads, event.stores)

        certificates.append(prove(tape, header, accesses=group_accesses, observe=observe))
        for tick, (want_reads, want_stores) in enumerate(group_accesses):
            per_slot = [precise[op.index] for op in by_tick.get(tick, ())]
            reads = set().union(*(r for r, _ in per_slot))
            stores = set().union(*(w for _, w in per_slot))
            check((reads, stores) == (want_reads, want_stores), f"per-slot footprint coverage at {tick}")
        traces.append(precise)
    edges, raw = scratch_edges(ops)
    order_options = {"stable_store_slots": True} if stable_store_slots or compact_store_frontier else {}
    if compact_store_frontier:
        order_options["frontier"] = True
    memory = memory_edges(ops, traces, **order_options)
    for pair, lag in memory.items():
        edges[pair] = max(edges.get(pair, 0), lag)
    graph = Graph(ops, edges, len(memory), raw, memory)
    check(not check_schedule(graph, [op.cycle for op in ops]), "source does not satisfy its own lifted graph")
    return graph, traces, certificates, audit_graph(graph, traces, **order_options)


def operations(tape):
    return Counter((engine, tuple(slot)) for bundle in tape for engine, slots in bundle.items() for slot in slots)


def replay(original, candidate, changed):
    check(operations(candidate) == operations(changed), "physical operation or operand changed")
    receipts = []
    for abi in (frozen_problem, problem):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inputs = abi.Input.generate(tree, 256, 16)
            initial = abi.build_mem_image(tree, inputs)

            def simulate(tape):
                machine = abi.Machine(initial[:], tape, abi.DebugInfo(scratch_map={}), n_cores=1)
                machine.enable_debug = machine.enable_pause = False
                machine.run()
                return machine.mem, machine.cycle

            stock, _ = simulate(original)
            baseline, _ = simulate(candidate)
            actual, clocks = simulate(changed)
            expected = initial[:]
            for _ in abi.reference_kernel2(expected, {}):
                pass
            index, values = initial[5:7]
            check(actual == baseline, "retiming changed final memory")
            check(actual[:index] == stock[:index] == initial[:index], "protected prefix differs")
            check(actual[values:] == stock[values:], "Values or suffix differs from native")
            check(actual[values : values + 256] == expected[values : values + 256], "reference Values differ")
            receipts.append({"header": initial[4], "seed": seed, "cycles": clocks})
    return receipts


def prepare(original, candidate, out, label, *, stable_store_slots=False, compact_store_frontier=False):
    graph, traces, frames, conflicts = source_graph(
        candidate, stable_store_slots=stable_store_slots, compact_store_frontier=compact_store_frontier
    )
    source_ticks = [op.cycle for op in graph.ops]
    hints = {"source": source_ticks, **{p: greedy(graph, p) for p in ("height", "original")}}
    for name, ticks in hints.items():
        check(not check_schedule(graph, ticks), f"invalid greedy hint {name}")
    key, hint = min(hints.items(), key=lambda item: max(item[1]))
    out.mkdir(exist_ok=True)
    hint_tape = emit(graph, hint, preserve_empty_ticks=True)
    counts = Counter(op.engine for op in graph.ops)
    measured = {
        "label": label,
        "source_sha256": digest(candidate),
        "source_ticks": len(candidate),
        "counts": dict(counts),
        "pooled_lanes": counts["alu"] + 8 * counts["valu"],
        "capacity_floors": {e: (counts[e] + cap - 1) // cap for e, cap in CAP.items()},
        "highest_scratch_word_plus_one": 1 + max(word for op in graph.ops for word in op.reads + op.writes),
        "stable_store_slots": stable_store_slots or compact_store_frontier,
        "compact_store_frontier": compact_store_frontier,
        "edges": len(graph.edges),
        "memory_edges": len(graph.memory),
        "memory_slots_per_abi": [len(t) for t in traces],
        "memory_audit": conflicts,
        "frame": frames,
        "hints": {name: max(ticks) + 1 for name, ticks in hints.items()},
        "selected_hint": key,
        "hint_sha256": digest(hint_tape),
        "hint_replay": replay(original, candidate, hint_tape),
    }
    (out / f"{label}-hint.json.gz").write_bytes(gzip.compress(compact(hint_tape), mtime=0))
    print(json.dumps({"prepare": measured}), flush=True)
    return graph, hint, measured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("scatter", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--dtime", type=float, default=4)
    parser.add_argument("--scatter-sha", default=SOURCE["scatter"])
    parser.add_argument("--scatter-label", default="scatter")
    parser.add_argument(
        "--stable-store-slots",
        action="store_true",
        help="let possibly aliasing stores share a later bundle in their original slot order",
    )
    parser.add_argument(
        "--compact-store-frontier",
        action="store_true",
        help="use the exactly equivalent compact memory graph with source-ordered stores",
    )
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--arm", choices=("original", "scatter", "both"), default="both")
    args = parser.parse_args()
    check(re.fullmatch(r"[0-9a-f]{64}", args.scatter_sha), "expected a pinned SHA-256 digest")
    check(
        re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.scatter_label) and args.scatter_label != "original",
        "invalid scatter output label",
    )
    original = read_tape(args.original, SOURCE["original"])
    sources = {"original": original, "scatter": read_tape(args.scatter, args.scatter_sha)}
    args.out.mkdir()
    for arm, candidate in sources.items():
        if args.arm not in ("both", arm):
            continue
        label = args.scatter_label if arm == "scatter" else arm
        graph, hint, notes = prepare(
            original,
            candidate,
            args.out,
            label,
            stable_store_slots=args.stable_store_slots,
            compact_store_frontier=args.compact_store_frontier,
        )
        if not args.prepare_only:
            starts, shifted, info = cpsat(
                graph,
                hint,
                args.dtime,
                240,
                workers=1,
                seed=0,
                log=False,
                use_mandatory_window_floor=True,
                propagate_mandatory_windows=True,
                record_first_incumbent=True,
            )
            proof = info.get("mandatory_window_floor")
            if proof:
                check(verify_mandatory_window_proof(graph, proof) == proof["bound"], "invalid mandatory window proof")
            check(not shifted, "fixed retiming changed physical engines")
            ticks = hint if starts is None else starts
            check(not check_schedule(graph, ticks), "selected schedule violates proved precedence")
            tape = emit(graph, ticks, preserve_empty_ticks=True)
            note = {
                "configured_deterministic_limit": args.dtime,
                "solve": info,
                "schedule_source": "greedy-hint" if starts is None else "cpsat",
                "selected_sha256": digest(tape),
                "replay": replay(original, candidate, tape),
            }
            notes.update(note)
            (args.out / f"{label}-selected.json.gz").write_bytes(gzip.compress(compact(tape), mtime=0))
            summary = {
                field: info.get(field) for field in ("status", "objective", "bound", "deterministic_time", "stop")
            }
            if proof:
                summary["verified_window_bound"] = proof["bound"]
            print(
                json.dumps({"label": label, "solve": summary, "selected_sha256": note["selected_sha256"]}), flush=True
            )
        (args.out / f"{label}-receipt.json").write_text(json.dumps(notes, indent=2) + "\n")


if __name__ == "__main__":
    main()
