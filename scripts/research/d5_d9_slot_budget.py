"""Measure the fixed-hash D5–D9 slot budget and price native hash-input cones."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random

import problem
from scripts.research.broadcast_carriers import discover, scalar_witness
from scripts.research.coissued_guard_credit import receipt as guard_receipt
from scripts.research.ssa_slot_cut import CAPACITY, IssuedGraph, backward_cut, work
from solver.count_bounds import affine_constant_views as affine
from upstream.tests import frozen_problem

ROUNDS = range(5, 10)
ENGINES = (*CAPACITY, "arith")
GRADED_SHA = "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23"
SEEDS = (123, 9241)


def read(path):
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def tag(graph, key):
    region = graph.region(key)
    return region.get("round"), region.get("kind")


def phase(graph, key):
    return (graph.model.ssa.get(graph.owner[key], {}).get("source_info") or {}).get("phase")


def select(graph, rounds, kind=None):
    return {
        key
        for key in graph.slots
        if (region := graph.region(key)).get("round") in rounds
        and region.get("kind") != "hash"
        and (kind is None or region.get("kind") == kind)
    }


def fixed_cut(graph, rounds=ROUNDS, kind=None):
    boundary = select(graph, rounds, kind)
    fixed = {
        key
        for key in graph.slots
        if (graph.region(key).get("round") is not None and key not in boundary) or phase(graph, key) == "store_data"
    }
    return backward_cut(graph.parents, fixed, boundary)


def hash_input_cut(graph, rounds):
    """Charge only the candidate slots in these rounds that feed retained hash cores.

    All setup and all cross-program representations are supplied free. Hash
    outputs break the walk, and the D10 address and tree restore are free.
    """
    boundary = select(graph, rounds)
    hashes = {
        key
        for key in graph.slots
        if (region := graph.region(key)).get("round") in rounds and region.get("kind") == "hash"
    }
    parents = {key: graph.parents[key] & boundary for key in hashes | boundary}
    return backward_cut(parents, hashes, boundary)


def grouped_exports(graph, cut):
    groups = defaultdict(set)
    for edge in cut.exports:
        producer, consumer = edge
        groups[(tag(graph, producer), tag(graph, consumer))].add(edge)
    summary = []
    for (left, right), edges in sorted(groups.items(), key=lambda row: str(row[0])):
        example = min(edges)
        summary.append(
            {
                "producer": left,
                "consumer": right,
                "edges": len(edges),
                "words": sum(len(graph.scratch[edge]) for edge in edges),
                "memory_edges": len(graph.memory & edges),
                "example_physical": example,
                "example_ssa": [graph.owner[key] for key in example],
            }
        )
    return summary


def witness(graph, kernel, cut, layouts=(7, 8)):
    """Replay the rejoined tape and inspect ports at their actual consuming bundles."""
    rejoined = graph.reconstruct(kernel, cut)
    if rejoined != kernel:
        raise ValueError("rejoined tape differs from its witness")
    hash_taps = defaultdict(set)
    address_taps, state_taps = set(), set()
    for edge in cut.exports:
        producer, consumer = edge
        rnd, kind = tag(graph, consumer)
        if kind == "hash":
            hash_taps[consumer].update(graph.scratch[edge])
        elif rnd == 10 and graph.slots[consumer][0] == "vload":
            address_taps.add(edge)
        elif rnd == 10 and graph.slots[consumer][0] == "^":
            state_taps.add(edge)
        else:
            raise ValueError(f"unexpected boundary export {producer} -> {consumer}")
    vlen, count = problem.VLEN, kernel["batch_size"]
    by_tick = defaultdict(list)
    observed_hash_ports = set()
    for consumer, words in hash_taps.items():
        rnd, _ = tag(graph, consumer)
        slot = graph.slots[consumer]
        group = graph.region(consumer)["group"]
        if slot[0] != "multiply_add" or words != set(range(slot[2], slot[2] + vlen)):
            raise ValueError("retained hash did not receive a complete first operand")
        observed_hash_ports.add((rnd, group))
        by_tick[consumer[0]].append(("mix", rnd, group, slot[2], None))
    if observed_hash_ports != {(rnd, g) for rnd in ROUNDS for g in range(count // vlen)}:
        raise ValueError("hash-input coverage differs from all D5–D9 groups")

    # Use the actual readout lane of each D10 VLOAD. Its start address may
    # differ between arms even when the selected tree word is identical.
    later_reads = defaultdict(set)
    for (producer, consumer), words in graph.scratch.items():
        if tag(graph, producer)[0] == tag(graph, consumer)[0] == 10:
            later_reads[producer].update(words)
    observed_d10_ports = set()
    d10_offsets = Counter()
    for producer, consumer in address_taps:
        group = graph.region(consumer)["group"]
        (base,) = graph.scratch[producer, consumer]
        lane = base - graph.slots[producer][1]
        (readout,) = later_reads[consumer]
        offset = readout - graph.slots[consumer][1]
        d10_offsets[offset] += 1
        observed_d10_ports.add((group, lane))
        by_tick[consumer[0]].append(("address", 10, group, base, (lane, offset)))
    if observed_d10_ports != {(g, lane) for g in range(count // vlen) for lane in range(vlen)}:
        raise ValueError("D10 address coverage differs from all items")

    observed_d10_state = set()
    for edge in state_taps:
        _, consumer = edge
        group = graph.region(consumer)["group"]
        (base,) = graph.scratch[edge]
        dest = graph.model.ssa[graph.owner[consumer]]["dest"]
        _, lane = graph.model.values[dest].lane_of
        observed_d10_state.add((group, lane))
        by_tick[consumer[0]].append(("state", 10, group, base, lane))
    if state_taps and observed_d10_state != observed_d10_ports:
        raise ValueError("D10 restored-state coverage differs from all items")

    finals = [key for key in cut.retained if key[1] == "store" and phase(graph, key) == "store_data"]
    for tick, engine, index in finals:
        opcode, base, _ = rejoined["instrs"][tick][engine][index]
        if opcode != "vstore":
            raise ValueError("expected the original vector output stores")
        by_tick[tick].append(("store", None, None, base, None))

    reports = []
    for model, header in ((frozen_problem, 7), (problem, 8)):
        if header not in layouts:
            continue
        for seed in SEEDS:
            rng_state = random.getstate()
            try:
                random.seed(seed)
                tree = model.Tree.generate(kernel["forest_height"])
                inputs = model.Input.generate(tree, count, kernel["rounds"])
            finally:
                random.setstate(rng_state)
            memory = model.build_mem_image(tree, inputs)
            trace = {}
            expected = list(model.reference_kernel2(memory.copy(), trace))[-1]
            machine = model.Machine(memory, rejoined["instrs"], model.DebugInfo({}), n_cores=1)
            machine.enable_debug = machine.enable_pause = False
            counters, stores = Counter(), Counter()
            step = machine.step
            tick = 0

            def observing_step(bundle, core):
                nonlocal tick
                for need, rnd, group, base, addr in by_tick[tick]:
                    if need == "mix":
                        for lane in range(vlen):
                            item = group * vlen + lane
                            row = (rnd, item)
                            if header == 7:
                                expected_mix = trace[(*row, "val")] ^ trace[(*row, "node_val")]
                            else:
                                expected_mix = trace[(*row, "val_after_xor")]
                            if core.scratch[base + lane] != expected_mix:
                                raise ValueError(f"prehash input differs at {header}/{seed}/{row}")
                            counters[need] += 1
                    elif need == "address":
                        lane, offset = addr
                        item = group * vlen + lane
                        if core.scratch[base] + offset != header + trace[(rnd, item, "idx")]:
                            raise ValueError(f"readout address differs at {header}/{seed}/{rnd}/{item}")
                        counters[need] += 1
                    elif need == "state":
                        item = group * vlen + addr
                        row = (rnd, item)
                        expected_state = trace[(*row, "val")]
                        if header == 8:
                            expected_state = trace[(*row, "val_after_xor")] ^ trace[(*row, "node_val")]
                        if core.scratch[base] != expected_state:
                            raise ValueError(f"restored state differs at {header}/{seed}/{row}")
                        counters[need] += 1
                    else:
                        stores.update(range(core.scratch[base], core.scratch[base] + vlen))
                tick += 1
                return step(bundle, core)

            machine.step = observing_step
            machine.run()
            indices, values = memory[5:7]
            if (
                machine.mem[:indices] != memory[:indices]
                or machine.mem[values : values + count] != expected[values : values + count]
                or machine.mem[values + count :] != memory[values + count :]
            ):
                raise ValueError(f"values or protected frame differs at {header}/{seed}")
            if stores != Counter(range(values, values + count)):
                raise ValueError(f"wrong final store coverage at {header}/{seed}")
            expected_counts = Counter(mix=len(ROUNDS) * count, address=count, state=len(observed_d10_state))
            if counters != expected_counts:
                raise ValueError(f"wrong tap coverage at {header}/{seed}")
            reports.append(
                {
                    "header": header,
                    "seed": seed,
                    "cycles": machine.cycle,
                    "mix_words": counters["mix"],
                    "d10_addresses": counters["address"],
                    "d10_restored_states": counters["state"],
                    "d10_vload_offsets": d10_offsets,
                    "final_words": len(stores),
                }
            )
    return reports


def budget(retained, horizon):
    capacity = {**CAPACITY, "arith": CAPACITY["alu"] + problem.VLEN * CAPACITY["valu"]}
    return {engine: capacity[engine] * horizon - retained[engine] for engine in ENGINES}


def woven_setup_delta(graph, kernel, source, recipe, retained):
    """Rebind the removed broadcasts to their original owners through compaction."""
    facts, pool = affine.families(source)
    pairs = max(pool.values(), key=len)
    program = kernel["instrs"]
    substitutions, removed = affine.cut(facts, pairs, affine.fixed_slots(source, program), program)
    if (removed | substitutions.keys()) - retained:
        raise ValueError("woven coefficients affect the replacement cone")
    striped, receipt = affine.materialize(kernel, source, recipe=recipe)
    if receipt["additional_bundles"]:
        raise ValueError("woven recipe changed the pinned calendar")
    original_at = {}
    sequence = defaultdict(int)
    for key in sorted(graph.slots.keys() - removed):
        tick, engine, _ = key
        position = (tick, engine)
        original_at[(*position, sequence[position])] = key
        sequence[position] += 1
    woven, edits = scalar_witness(striped, *discover(striped))
    scalar_broadcasts = {original_at[tick, "valu", index] for tick, index, _ in edits}
    if scalar_broadcasts - retained:
        raise ValueError("scalar broadcast replacement changes the replacement cone")
    removed_work = work(removed | scalar_broadcasts)
    added_work = {engine: receipt["construction"].get(engine, 0) for engine in CAPACITY}
    added_work["arith"] = added_work["alu"] + problem.VLEN * added_work["valu"]
    delta = {engine: added_work[engine] - removed_work[engine] for engine in ENGINES}
    issued = work(
        (tick, engine, slot)
        for tick, bundle in enumerate(woven["instrs"])
        for engine, slots in bundle.items()
        for slot in range(len(slots))
    )
    total = work(graph.slots)
    if issued != {engine: total[engine] + delta[engine] for engine in ENGINES}:
        raise ValueError("woven constructor issue delta differs from the owned changes")
    return {"added": added_work, "removed": removed_work, "delta": delta}


def analyze(prefix, horizon, *, require_graded=False, layouts=(7, 8), guarded=None, woven=None):
    kernel, kernel_sha = read(Path(f"{prefix}.kernel.json"))
    source, source_sha = read(Path(f"{prefix}.ssa.json"))
    if require_graded and kernel_sha != GRADED_SHA:
        raise ValueError("input differs from the archived graded 895 tape")
    graph = IssuedGraph(kernel, source)
    cut = fixed_cut(graph)
    if cut.unused:
        raise ValueError("unexpected work outside the retained and replacement cones")
    retained = work(cut.retained)
    replaced = work(cut.replacement)
    remaining = budget(retained, horizon)
    cones = {}
    for end in (8, 9):
        closed = hash_input_cut(graph, range(5, end + 1))
        cones[end] = {
            "work": work(closed.replacement),
            "by_round": {
                rnd: work(k for k in closed.replacement if tag(graph, k)[0] == rnd) for rnd in range(5, end + 1)
            },
        }
    narrow = {}
    for rounds, kind in (((7,), "tree_access:gather"), ((7,), None), ((5, 7), None)):
        small = fixed_cut(graph, rounds, kind)
        narrow[kind or ",".join(map(str, rounds))] = {
            "replace": work(small.replacement),
            "budget": budget(work(small.retained), horizon),
        }

    result = {
        "kernel_sha256": kernel_sha,
        "ssa_sha256": source_sha,
        "total": work(graph.slots),
        "retained": retained,
        "replaced": replaced,
        "untagged_setup_retained": work(
            k for k in cut.retained if graph.region(k).get("round") is None and phase(graph, k) != "store_data"
        ),
        "untagged_setup_replaced": work(k for k in cut.replacement if graph.region(k).get("round") is None),
        "replaced_by_round": {rnd: work(k for k in cut.replacement if tag(graph, k)[0] == rnd) for rnd in ROUNDS},
        "budget": remaining,
        "required_net_credit_at_fixed_binding": {
            engine: max(0, replaced[engine] - remaining[engine]) for engine in ENGINES
        },
        "memory_raw_edges": len(graph.memory),
        "import_edges": len(cut.imports),
        "import_memory_edges": len(cut.imports & graph.memory),
        "exports": grouped_exports(graph, cut),
        "witness_replays": witness(graph, kernel, cut, layouts),
        "hash_input_cones": cones,
        "narrow_cuts": narrow,
    }
    if guarded:
        delta = guarded["added_guard"]["arith"]
        retained = retained | {
            "alu": retained["alu"] + delta,
            "arith": retained["arith"] + delta,
            "flow": retained["flow"] + guarded["added_guard"]["flow"] - guarded["replaced_by_guard"]["flow"],
        }
        result["guarded_retained"] = retained
        result["guarded_budget"] = budget(retained, horizon)
    if woven:
        changes = woven_setup_delta(graph, kernel, source, woven, cut.retained)
        retained = {engine: retained[engine] + changes["delta"][engine] for engine in ENGINES}
        result["woven_setup"] = changes
        result["woven_guarded_retained"] = retained
        result["woven_guarded_budget"] = budget(retained, horizon)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graded", type=Path, help="capture prefix before .kernel.json and .ssa.json")
    parser.add_argument("--native", action="append", default=[], type=Path, help="candidate capture prefix, repeatable")
    parser.add_argument("--guard-directory", type=Path, help="pinned fixed 7/8 arms and dual-coissued.kernel.json")
    parser.add_argument("--woven-recipes", type=Path, help="woven recipes for the guarded arms")
    parser.add_argument("--horizon", type=int, default=860)
    args = parser.parse_args()
    if args.woven_recipes and not args.guard_directory:
        parser.error("--woven-recipes requires --guard-directory")
    report = {
        "horizon": args.horizon,
        "graded": analyze(args.graded, args.horizon, require_graded=True),
        "native": {str(prefix): analyze(prefix, args.horizon) for prefix in args.native},
    }
    if args.guard_directory:
        guard = guard_receipt(args.guard_directory, args.horizon)
        report["guarded"] = {
            h: analyze(
                args.guard_directory / h,
                args.horizon,
                layouts=(int(h),),
                guarded=guard["paths"][h],
                woven=read(args.woven_recipes / f"header-{h}.json")[0] if args.woven_recipes else None,
            )
            for h in ("7", "8")
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
