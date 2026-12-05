"""Retiming controls for the native 883 tape and three routed field families."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import random

import route_replay
from route_replay import check
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import CAP, Graph, asap, check_schedule, condense, heights, scratch_edges
from scripts.reschedule_kernel import capacity_window_floor, cpsat, emit, greedy
from verification.memory_alias import KOp


# The later route builder added an opt-in padding analysis. The default
# reconstructs the old tape, which verification still checks arm by arm.
COMPATIBLE_ROUTE_REPLAY = (
    "042b139ed008ac4b44d3f1f0e2e7323e3c29368c3035070216f90468bffc4eae",
    "e6e8f7be96719627225a3c96691f293f0fc8f266f1602a9a9ab382b587191218",
)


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
            check(engine in CAP and len(slots) <= CAP[engine], f"invalid {engine} issue group at cycle {tick}")
            for slot in slots:
                check(slot[0] not in {"halt", "pause", "jump", "cond_jump"}, f"control-flow operation: {slot}")
                write_ranges, read_ranges = slot_effects(engine, slot)
                writes, inputs = words(write_ranges), words(read_ranges)
                check(all(0 <= word < 1536 for word in writes + inputs), f"scratch address out of range: {slot}")
                check(not (issued_writes & set(writes)), f"overlapping scratch writes at cycle {tick}")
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
    check(operations(tape) == operations(source_tape), "retimed tape changed the physical operation multiset")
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
            check(source == expected == actual, f"memory mismatch for header {memory[4]}, seed {seed}")
            ref = memory[:]
            for _ in abi.reference_kernel2(ref, {}):
                pass
            start = memory[6]
            check(
                actual[start : start + 256] == ref[start : start + 256],
                f"reference mismatch for header {memory[4]}, seed {seed}",
            )
            results.append(dict(header=memory[4], seed=seed, cycles=cycles))
    return results


def prepare(archive):
    from ortools import __version__

    kernel, identity = route_replay.load_study(archive)
    receipt = dict(
        memory_mode="ordered-commits",
        native_tape_sha256=identity["tape_sha256"],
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
    return kernel["instrs"], receipt


def choose_hint(graph, original_ticks):
    check(not check_schedule(graph, original_ticks), "source tape violates the retiming graph")
    greedy_ticks = greedy(graph)
    check(not check_schedule(graph, greedy_ticks), "greedy schedule violates the retiming graph")
    greedy_cycles = max(greedy_ticks) + 1
    return (greedy_ticks if greedy_cycles < max(original_ticks) + 1 else original_ticks), greedy_cycles


def retime(graph, hint):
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
    check(not shifted, "fixed retiming changed a physical encoding")
    check(schedule is not None or info["status"] == "UNKNOWN", f"retiming failed: {info['status']}")
    return schedule if schedule is not None else hint, dict(
        solve=info,
        incumbent_source="CP-SAT" if schedule is not None else "verified hint",
    )


def write_json(path, value, **format_options):
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, **format_options)
        output.write("\n")


def check_fields(actual, expected, scope):
    for key, value in actual.items():
        check(key in expected and value == expected[key], f"{scope} mismatch: {key}")


def check_route_replay_source(expected, current):
    check(
        expected == current or (expected, current) == COMPATIBLE_ROUTE_REPLAY, "receipt mismatch: route_replay_sha256"
    )


def check_solver_receipt(graph, arm, expected):
    """Recompute structural bounds and check solver diagnostics for consistency."""
    solve = expected["solve"]
    condensed = condense(graph)
    heads, tails = asap(graph, condensed), heights(graph, condensed)
    critical_path = max(head + tail for head, tail in zip(heads, tails, strict=True))
    floor = capacity_window_floor(graph, heads, tails, set())
    check_fields(
        dict(critical_path=critical_path, capacity_floor=floor, horizon=arm["hint_cycles"], encoding="fixed"),
        solve,
        "solver structure",
    )
    check(
        isfinite(solve["deterministic_time"]) and solve["deterministic_time"] >= 0,
        "invalid consumed deterministic time",
    )
    status = solve["status"]
    bound = solve["bound"]
    if expected["incumbent_source"] == "CP-SAT":
        check(status in {"FEASIBLE", "OPTIMAL"}, "solver incumbent requires a feasible status")
        check(solve["objective"] == arm["physical_cycles"], "solver objective differs from physical cycles")
        structural_lower_bound = max(arm["resource_floor"], critical_path, floor["bound"])
        check(
            structural_lower_bound <= bound <= solve["objective"],
            "solver bound is inconsistent with the verified graph and schedule",
        )
        if status == "OPTIMAL":
            check(bound == solve["objective"], "optimal status requires equal bound and objective")
    else:
        check(expected["incumbent_source"] == "verified hint", "invalid incumbent source")
        check(status == "UNKNOWN" and solve["objective"] is None, "a hint-only receipt requires an incomplete solve")
        check(arm["physical_cycles"] == arm["hint_cycles"], "hint-only receipt differs from verified hint length")
        check(0 <= bound <= arm["physical_cycles"], "solver bound is inconsistent with the verified hint")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--verify-receipt", type=Path, help="verify schedule data without solving")
    args = parser.parse_args()
    field_counts = (0, 1, 2, 4)
    if args.verify_receipt is not None:
        check(args.out.is_dir() and not args.out.is_symlink(), "verification requires an existing output directory")
    else:
        check(not args.out.exists() and not args.out.is_symlink(), "solving requires a fresh output directory")
    original, receipt = prepare(args.archive)
    expected = json.loads(args.verify_receipt.read_text()) if args.verify_receipt else None
    if expected is not None:
        keys = ("memory_mode", "native_tape_sha256", "native_ssa_sha256", "settings")
        check_fields({key: receipt[key] for key in keys}, expected, "receipt")
        check_route_replay_source(expected.get("route_replay_sha256"), receipt["route_replay_sha256"])
        check(tuple(row["fields"] for row in expected["arms"]) == field_counts, "unexpected receipt arms")
    else:
        args.out.mkdir()

    for fields in field_counts:
        if fields:
            _, tape, _, sites, reported_scratch = route_replay.make(args.archive, fields)
        else:
            tape, sites, reported_scratch = original, {}, None
        graph, store_groups = conservative_graph(tape)
        original_ticks = [op.cycle for op in graph.ops]
        hint, greedy_cycles = choose_hint(graph, original_ticks)
        source_digest = digest(tape)
        path = args.out / f"retimed-{fields}.json"
        ticks_path = args.out / f"ticks-{fields}.json"
        if expected is not None:
            expected_arm = next(row for row in expected["arms"] if row["fields"] == fields)
            check(source_digest == expected_arm["source_tape_sha256"], f"source tape digest mismatch: {fields}")
            physical_ticks = json.loads(ticks_path.read_text())
            check(
                digest(physical_ticks) == expected_arm["issue_cycles_sha256"], f"issue cycle digest mismatch: {fields}"
            )
        else:
            physical_ticks, measured = retime(graph, hint)

        check(
            len(physical_ticks) == graph.n and all(type(tick) is int and tick >= 0 for tick in physical_ticks),
            f"invalid issue cycle list: {fields}",
        )
        check(not check_schedule(graph, physical_ticks), f"invalid retimed schedule: {fields}")
        physical_incumbent = emit(graph, physical_ticks, preserve_empty_ticks=True)
        physical_digest = digest(physical_incumbent)
        if expected is not None:
            check(physical_digest == expected_arm["physical_tape_sha256"], f"emitted tape digest mismatch: {fields}")
            check(digest(json.loads(path.read_text())) == physical_digest, f"stored tape digest mismatch: {fields}")
        replay = verify(physical_incumbent, original, tape)
        check(all(run["cycles"] == len(physical_incumbent) for run in replay), f"actual cycle count differs: {fields}")

        counts = Counter(op.engine for op in graph.ops)
        resources = max((counts[e] + cap - 1) // cap for e, cap in CAP.items())
        scratch = max(word for op in graph.ops for word in op.reads + op.writes) + 1
        check(reported_scratch is None or scratch <= reported_scratch, f"route scratch bound exceeded: {fields}")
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
            greedy_cycles=greedy_cycles,
            hint_cycles=max(hint) + 1,
        )
        if expected is not None:
            check_fields(arm, expected_arm, f"{fields}-field arm")
            check_solver_receipt(graph, arm, expected_arm)
            print(f"{fields} fields: verified {len(physical_incumbent)} cycles under both ABIs", flush=True)
            continue

        write_json(path, physical_incumbent, separators=(",", ":"))
        write_json(ticks_path, physical_ticks, separators=(",", ":"))
        arm.update(measured)
        receipt["arms"].append(arm)
        print(json.dumps(arm), flush=True)

    if expected is None:
        write_json(args.out / "retiming-receipt.json", receipt, indent=2)
    else:
        if expected["route_replay_sha256"] != receipt["route_replay_sha256"]:
            print(f"Recorded solve route builder: {expected['route_replay_sha256']}")
            print(f"Verified reconstruction route builder: {receipt['route_replay_sha256']}")
        print("Verified the physical incumbents and checked the recorded solver diagnostics for consistency.")


if __name__ == "__main__":
    main()
