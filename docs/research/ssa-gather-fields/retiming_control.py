"""Retiming controls for the native 883 tape and three routed field families."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random

import route_replay
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import CAP, Graph, check_schedule, scratch_edges
from scripts.reschedule_kernel import cpsat, emit, greedy
from verification.memory_alias import KOp


def digest(data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


def words(ranges):
    return [start + offset for start, width in ranges for offset in range(width)]


def conservative_graph(tape):
    """Keep each read between the same contiguous groups of memory commits.

    Stores originally coissued remain coissued in slot order. Distinct store
    groups stay at least a cycle apart. A load remains after the prior commit
    and no later than the next store group (within the cycle it reads first).
    All loads with the same before/after stores may otherwise move freely.
    """
    ops = []
    stores = defaultdict(list)
    reads = []
    for tick, bundle in enumerate(tape):
        issued_writes = set()
        for engine, slots in bundle.items():
            assert engine in CAP, (tick, engine)
            assert len(slots) <= CAP[engine], (tick, engine)
            for slot in slots:
                assert slot[0] not in {"halt", "pause", "jump", "cond_jump"}, slot
                write_ranges, read_ranges = slot_effects(engine, slot)
                writes, inputs = words(write_ranges), words(read_ranges)
                assert all(0 <= word < 1536 for word in writes + inputs)
                assert not (issued_writes & set(writes))
                issued_writes.update(writes)
                op = KOp(len(ops), tick, engine, list(slot), inputs, writes)
                ops.append(op)
                if engine == "store":
                    stores[tick].append(op.index)
                elif engine == "load" and slot[0] != "const":
                    reads.append(op.index)

    memory = {}
    store_ticks = sorted(stores)
    for prev, current in zip(store_ticks, store_ticks[1:]):
        memory[stores[prev][0], stores[current][0]] = 1
    for group in stores.values():
        for op in group[1:]:
            memory[group[0], op] = memory[op, group[0]] = 0
    for idx in reads:
        at = bisect_left(store_ticks, ops[idx].cycle)
        if at:
            memory[stores[store_ticks[at - 1]][0], idx] = 1
        if at < len(store_ticks):
            memory[idx, stores[store_ticks[at]][0]] = 0
    edges, raw = scratch_edges(ops)
    for edge, delay in memory.items():
        edges[edge] = max(edges.get(edge, 0), delay)
    return Graph(ops, edges, len(memory), raw, memory), len(store_ticks)


def operations(tape):
    return Counter((engine, tuple(slot)) for bundle in tape for engine, slots in bundle.items() for slot in slots)


def verify(tape, reference_tape, source_tape):
    assert operations(tape) == operations(source_tape)
    results = []
    for abi in (route_replay.upstream, route_replay.local):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inp = abi.Input.generate(tree, 256, 16)
            memory = abi.build_mem_image(tree, inp)
            expected, _, _ = route_replay.run(abi, reference_tape, memory, {})
            source, _, _ = route_replay.run(abi, source_tape, memory, {})
            actual, _, cycles = route_replay.run(abi, tape, memory, {})
            assert source == expected == actual, (memory[4], seed)
            ref = memory[:]
            for _ in abi.reference_kernel2(ref, {}):
                pass
            start = memory[6]
            assert actual[start : start + 256] == ref[start : start + 256]
            results.append(dict(header=memory[4], seed=seed, cycles=cycles))
    return results


def prepare(archive, out):
    from ortools import __version__

    kernel, identity = route_replay.load_study(archive)
    receipt = dict(
        memory_mode="ordered-commits",
        native_kernel_sha256=sha256((archive / "native.kernel.json").read_bytes()).hexdigest(),
        native_ssa_sha256=identity["ssa_sha256"],
        route_replay_sha256=sha256(Path(route_replay.__file__).read_bytes()).hexdigest(),
        ortools_version=__version__,
        settings=dict(
            deterministic_limit=4.0,
            seed=0,
            workers=1,
            wall_backstop_seconds=240,
            hint="better of original and generic height-greedy (tie original)",
            encoding="fixed physical scratch and exact instruction multiset",
        ),
        arms=[],
    )
    out.mkdir(parents=True, exist_ok=True)
    return kernel["instrs"], receipt


def retime(graph, original_ticks):
    assert not check_schedule(graph, original_ticks)
    greedy_ticks = greedy(graph)
    assert not check_schedule(graph, greedy_ticks)
    initial = max(original_ticks) + 1
    greedy_bound = max(greedy_ticks) + 1
    hint = greedy_ticks if greedy_bound < initial else original_ticks
    schedule, shifted, info = cpsat(
        graph,
        hint,
        4.0,
        240,
        workers=1,
        log=False,
        seed=0,
        record_first_incumbent=True,
    )
    assert not shifted
    return schedule if schedule is not None else hint, dict(
        greedy_cycles=greedy_bound,
        hint_cycles=max(hint) + 1,
        solve=info,
        incumbent_source="CP-SAT" if schedule is not None else "verified hint",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--verify-receipt", type=Path, help="verify existing emitted schedules without solving")
    args = parser.parse_args()
    original, receipt = prepare(args.archive, args.out)
    expected = json.loads(args.verify_receipt.read_text()) if args.verify_receipt else None
    if expected is not None:
        for key in ("memory_mode", "native_kernel_sha256", "native_ssa_sha256", "route_replay_sha256", "settings"):
            assert receipt[key] == expected[key], f"receipt mismatch: {key}"

    for fields in (0, 1, 2, 4):
        if fields:
            _, tape, _, sites, reported_scratch = route_replay.make(args.archive, fields)
        else:
            tape, sites, reported_scratch = original, {}, None
        graph, store_groups = conservative_graph(tape)
        original_ticks = [op.cycle for op in graph.ops]
        source_digest = digest(tape)
        path = args.out / f"retimed-{fields}.json"
        ticks_path = args.out / f"ticks-{fields}.json"
        if expected is not None:
            expected_arm = next(row for row in expected["arms"] if row["fields"] == fields)
            assert source_digest == expected_arm["source_tape_sha256"], f"source tape digest mismatch: {fields}"
            physical_ticks = json.loads(ticks_path.read_text())
            assert digest(physical_ticks) == expected_arm["issue_cycles_sha256"], (
                f"issue cycle digest mismatch: {fields}"
            )
        else:
            physical_ticks, measured = retime(graph, original_ticks)

        assert len(physical_ticks) == graph.n and all(type(tick) is int and tick >= 0 for tick in physical_ticks)
        assert not check_schedule(graph, physical_ticks)
        physical_incumbent = emit(graph, physical_ticks, preserve_empty_ticks=True)
        physical_digest = digest(physical_incumbent)
        if expected is not None:
            assert physical_digest == expected_arm["physical_tape_sha256"], f"emitted tape digest mismatch: {fields}"
            assert digest(json.loads(path.read_text())) == physical_digest, f"stored tape digest mismatch: {fields}"
        replay = verify(physical_incumbent, original, tape)
        assert all(run["cycles"] == len(physical_incumbent) for run in replay)
        if expected is not None:
            assert len(physical_incumbent) == expected_arm["physical_cycles"], f"physical cycle mismatch: {fields}"
            assert replay == expected_arm["replay"], f"replay mismatch: {fields}"
            print(f"{fields} fields: verified {len(physical_incumbent)} cycles under both ABIs", flush=True)
            continue

        counts = Counter(op.engine for op in graph.ops)
        resources = max((counts[e] + cap - 1) // cap for e, cap in CAP.items())
        scratch = max(word for op in graph.ops for word in op.reads + op.writes) + 1
        assert reported_scratch is None or scratch <= reported_scratch
        path.write_text(json.dumps(physical_incumbent, separators=(",", ":")))
        ticks_path.write_text(json.dumps(physical_ticks, separators=(",", ":")))
        arm = dict(
            fields=fields,
            sites=sites,
            issue_counts=dict(counts),
            resource_floor=resources,
            source_cycles=max(original_ticks) + 1,
            source_bundles=len(tape),
            ops=graph.n,
            ordering_edges=len(graph.edges),
            memory_edge_count=graph.mem_edges,
            store_groups=store_groups,
            scratch_high_water=scratch,
            source_tape_sha256=source_digest,
            physical_cycles=len(physical_incumbent),
            physical_tape_sha256=physical_digest,
            issue_cycles_sha256=digest(physical_ticks),
            replay=replay,
            **measured,
        )
        receipt["arms"].append(arm)
        (args.out / "retiming-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(arm), flush=True)


if __name__ == "__main__":
    main()
