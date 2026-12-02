"""Trace the late packed dispatch and price the two-region cut on the same path."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random

import problem
from problem import VLEN
from scripts.research.d5_d9_slot_budget import fixed_cut, woven_setup_delta
from scripts.research.public_d5_d9_cone import PINS, closure, donated_counts, trace
from scripts.research.ssa_slot_cut import CAPACITY, IssuedGraph, work
from solver.count_bounds.replay import memory_matches
from upstream.tests import frozen_problem
from upstream.tests.frozen_problem import HASH_STAGES


def slots(nodes):
    return {node[:3] for node in nodes}


def detail(graph, nodes):
    return {
        "issued": work(slots(nodes)),
        "demanded_arithmetic_lanes": donated_counts(nodes)["arith"],
        "opcodes": dict(sorted(Counter(graph["slots"][slot][0] for slot in slots(nodes)).items())),
    }


def variants(code):
    """Find variable sources across each equal-shape, two-bundle exit family."""
    families = defaultdict(list)
    for pc, bundle in enumerate(code):
        for slot in bundle.get("flow", ()):
            if slot[0] in ("jump_indirect", "jump") and pc > 0:
                families[tuple(slot)].append(pc - 1)
    sources = defaultdict(dict)
    for starts in families.values():
        if len(starts) < 2:
            continue
        for offset in range(2):
            for engine, operand_at in (("alu", (2, 3)), ("store", (2,))):
                columns = [code[start + offset].get(engine, ()) for start in starts]
                if len(set(map(len, columns))) != 1:
                    raise ValueError("different shapes within one case family")
                for index, column in enumerate(zip(*columns)):
                    operands = [i for i in operand_at if len({row[i] for row in column}) > 1]
                    if not operands:
                        continue
                    if len(operands) != 1:
                        raise ValueError("case instruction varies in two source operands")
                    operand = operands[0]
                    forms = {tuple(row[:operand] + row[operand + 1 :]) for row in column}
                    addresses = {row[operand] for row in column}
                    opcodes = {"alu": ("^",), "store": ("store", "vstore")}[engine]
                    if len(forms) != 1 or len(addresses) != 8 or column[0][0] not in opcodes:
                        raise ValueError(
                            f"unexpected operand forms for {engine} slot {index} at PC {starts[0] + offset}"
                        )
                    for start in starts:
                        sources[start + offset][engine, index] = addresses
    return sources


def public_run(code, seed, choices, reads, *, ownership=None, export_ownership=False):
    graph = {}
    deep = trace(code, 861, seed, capture=graph, extra_reads=reads)
    parents = graph["parents"]
    stops = set().union(*graph["tails"].values())
    mix = graph["mix_operands"]
    pcs = graph["pcs"]
    stores = graph["stores"]
    arms = graph["select_arms"]
    versions = graph["extra_versions"]
    key_roots = {source for source, _ in graph["targets"].values()}
    case_ticks = {
        tick
        for jump, (_, target) in graph["targets"].items()
        for tick in (jump[0] + 1, jump[0] + 2)
        if pcs[jump[0] + 1] == target
    }
    if len(case_ticks) != 2 * len(graph["targets"]):
        raise ValueError("indirect branches did not enter distinct two-bundle cases")
    control = {(*slot, 0) for slot, op in graph["slots"].items() if op[0] in ("jump_indirect", "jump")}
    case_nodes = {
        token for token in parents if token[0] in case_ticks and (token[1], token[2]) in choices[pcs[token[0]]]
    }
    r14_mix, r15_mix = {}, {}
    table = set()
    reference, memory = graph["reference"], graph["memory"]
    bias = HASH_STAGES[-1][1]
    for token in case_nodes:
        if token[1] != "alu":
            continue
        (round_, item), record, state, node = mix[token]
        if round_ != 14 or graph["heads"][round_, item] != {token}:
            raise ValueError("case XOR did not feed an exact R14 prehash")
        r14_mix[item] = token
        possible = {memory[memory[4] + i] ^ bias for i in range(7, 15)}
        seen = [versions[token[0]][addr] for addr in choices[pcs[token[0]]][token[1:3]]]
        if {value for _, value in seen} != possible or (record, node) not in seen or state not in stops:
            raise ValueError("R14 case alternatives are not the expected table")
        table.update(source for source, _ in seen)

    # On the actual control path both children are produced. Follow each final
    # select arm independently even though the value cone follows only one.
    both_arms = {}
    used_stores = set()
    for item in r14_mix:
        (mix_word,) = graph["heads"][15, item]
        (round_, matched_item), child_select, state, _ = mix[mix_word]
        if (round_, matched_item) != (15, item) or state not in stops:
            raise ValueError("missing exact R15 prehash")
        _, *sources = arms[child_select]
        r15_mix[item] = mix_word
        idx = reference[14, item, "idx"]
        actual_children = {memory[memory[4] + child] ^ bias for child in (2 * idx + 1, 2 * idx + 2)}
        stored_children = set()
        for source in sources:
            (store,) = closure(parents, [source], stops) & case_nodes
            if store not in stores:
                raise ValueError("R15 child did not come from a case store")
            used_stores.add(store)
            value = stores[store][2]
            stored_children.add(value)
            (side,) = [s for s in (1, 2) if value == memory[memory[4] + 2 * idx + s] ^ bias]
            possible = {memory[memory[4] + 2 * i + side] ^ bias for i in range(7, 15)}
            seen = [versions[store[0]][addr + store[3]] for addr in choices[pcs[store[0]]][store[1:3]]]
            if {word for _, word in seen} != possible or stores[store][1] not in {root for root, _ in seen}:
                raise ValueError("R15 case alternatives are not the expected child table")
            table.update(root for root, _ in seen)
        if stored_children != actual_children:
            raise ValueError("R15 select does not consume both correct children")
        both_arms[child_select] = tuple(arms[child_select])
    case_store_words = {token for token in case_nodes if token[1] == "store"}
    if slots(used_stores) != slots(case_store_words):
        raise ValueError("R15 audit left a variable case store unassigned")
    if len(r14_mix) != len(used_stores) // 2 or None in table or None in key_roots:
        raise ValueError("incomplete table or key provenance")
    groups = sorted({item // VLEN for item in r14_mix})
    if set(r14_mix) != {g * VLEN + lane for g in groups for lane in range(VLEN)}:
        raise ValueError("dispatch covers partial vector groups")

    routing_parents = parents | both_arms
    r15_roots = set(r15_mix.values())
    direct_store_readers = defaultdict(set)
    for load, (_, _, _, _, store, _) in graph["load_address"].items():
        if store in case_store_words:
            direct_store_readers[store].add(load)
    other_r15_heads = set().union(
        *(roots for (rnd, item), roots in graph["heads"].items() if rnd == 15 and item not in r15_mix)
    )
    all_select_parents = parents | {
        token: tuple(root for root in roots if root is not None) for token, roots in arms.items()
    }
    other_r15_reads = closure(all_select_parents, other_r15_heads, stops)
    other_r15_stores = case_store_words & other_r15_reads
    if other_r15_stores:
        raise ValueError("variable case store also feeds a non-dispatched R15 group")
    surviving_store_words = {
        address for address, token in graph["memory_versions"].items() if token in case_store_words
    }
    r14_roots = set(r14_mix.values())
    # A table version is a port between provisioning and the operand-routing
    # work. Include all alternative sources at the actual selected case PCs.
    routing = closure(routing_parents, r14_roots | r15_roots, stops | table)
    key = closure(parents, key_roots, stops)
    key_from_bits = closure(parents, key_roots, stops | graph["branch_bits"].keys())
    table_setup = closure(parents, table, stops)
    late = routing | key | control | table_setup
    deep_nodes = graph["deep_charged"]
    late_loads = {}
    for token in sorted(node for node in late if node[1] == "load"):
        row = late_loads.setdefault(
            token[:3],
            {
                "pc": pcs[token[0]],
                "opcode": graph["slots"][token[:3]][0],
                "words": [],
            },
        )
        if token in graph["load_address"]:
            address, _, _, _, prior, fixed = graph["load_address"][token]
            row["words"].append(
                {
                    "address": address,
                    "writer": prior,
                    "tree_word": address - memory[4] if fixed and memory[4] <= address < memory[5] else None,
                }
            )
    if ownership is not None:
        ownership.update(late=slots(late), deep=slots(deep_nodes), late_nodes=late, deep_nodes=deep_nodes)
    distinct = slots(late) - slots(deep_nodes)
    overlap = slots(late) & slots(deep_nodes)
    # Engine issues are atomic. A partially visited VALU contributes its full
    # instruction cost in the fixed-binding row, even when the lane row is low.
    result = {
        "seed": seed,
        "cycles": deep["cycles"],
        "groups": groups,
        "case_stages": len(graph["targets"]),
        "case_ticks": len(case_ticks),
        "case_body_gross": work(slot for slot in graph["slots"] if slot[0] in case_ticks),
        "control": detail(graph, control),
        "key_target": detail(graph, key),
        "key_target_from_existing_bits": detail(graph, key_from_bits),
        "target_writers": [
            {"pc": pcs[source[0]], "slot": list(source[1:]), "opcode": graph["slots"][source[:3]][0]}
            for source, _ in graph["targets"].values()
        ],
        "table_source_words": len(table),
        "table_setup": detail(graph, table_setup),
        "r14_prehash": detail(graph, r14_roots),
        "r15_case_stores": detail(graph, used_stores),
        "r15_case_store_word_effects": {
            "written_words": len(case_store_words),
            "distinct_word_versions_read_by_later_loads": len(direct_store_readers),
            "extra_written_word_versions_read_by_later_loads": len(direct_store_readers.keys() - used_stores),
            "other_r15_group_word_versions": len(other_r15_stores),
            "surviving_addresses_by_region": dict(
                Counter(
                    "header"
                    if addr < memory[4]
                    else "tree"
                    if addr < memory[5]
                    else "indices"
                    if addr < memory[6]
                    else "values-or-padding"
                    for addr in surviving_store_words
                )
            ),
        },
        "r15_routing_and_prehash": detail(graph, routing - r14_roots),
        "r15_prehash": detail(graph, r15_roots),
        "late": detail(graph, late),
        "deep": detail(graph, deep_nodes),
        "late_additional": {
            "issued": work(distinct),
            "demanded_arithmetic_lanes": donated_counts(late - deep_nodes)["arith"],
        },
        "late_load_sites": [
            {"issue": list(issue), **row, "shared_with_deep": issue in overlap}
            for issue, row in sorted(late_loads.items())
        ],
        "shared_issues": work(overlap),
        "shared_issue_sites": [list(slot) for slot in sorted(overlap)],
        "shared_load_sites": [list(slot) for slot in sorted(overlap) if slot[1] == "load"],
        "deep_late_union": detail(graph, deep_nodes | late),
    }
    if export_ownership:
        prefix_roots = set().union(*(roots for (rnd, _), roots in graph["heads"].items() if 5 <= rnd <= 7))
        prefix = closure(parents, prefix_roots, parents.keys() - deep_nodes)
        suffix = deep_nodes - prefix
        carries = sorted((parent, child) for child in suffix for parent in parents[child] if parent in prefix)
        if not carries:
            raise ValueError("public D8–D9 cut has no observed producer handoff")
        result["ownership"] = {
            **{name: sorted(slots(nodes)) for name, nodes in (("prefix", prefix), ("suffix", suffix), ("late", late))},
            "carry_words": len({p for p, _ in carries}),
            "carry_edges": len(carries),
            "carry_sha256": hashlib.sha256(json.dumps(carries).encode()).hexdigest(),
            "early_load_coordinates": [
                [tick, pcs[tick], index]
                for tick, engine, index in sorted(slots(deep_nodes))
                if engine == "load" and tick < min(t[0] for t in graph["targets"])
            ],
        }
    return result


def native_cut(graph, groups):
    """Find the native packet fields and the replaceable R14/R15 prehash work."""
    deep = fixed_cut(graph)
    by_group = {}
    for group in groups:
        packet, fused = set(), set()
        for slot in deep.retained:
            region = graph.region(slot)
            if region.get("group") != group:
                continue
            if (region.get("round"), region.get("kind")) == (14, "tree_access:gather"):
                if graph.slots[slot][0] == "^":
                    fused.add(slot)
                else:
                    packet.add(slot)
            if (region.get("round"), region.get("kind")) == (15, "node_xor"):
                fused.add(slot)
        if work(packet) != {"alu": 0, "valu": 1, "load": 8, "store": 0, "flow": 3, "arith": 8}:
            raise ValueError(f"unexpected native R14 packet shape in group {group}")
        full = packet | fused
        if any(producer in packet and consumer not in full for producer, consumer in graph.scratch):
            raise ValueError(f"packet scratch output escapes group {group}")
        exported = defaultdict(set)
        for (producer, consumer), words in graph.scratch.items():
            if producer not in full or consumer in full:
                continue
            region = graph.region(consumer)
            if region.get("group") != group or region.get("kind") != "hash":
                raise ValueError(f"non-hash scratch output escapes group {group}")
            exported[region.get("round")].update((producer, word) for word in words)
        if {round_: len(words) for round_, words in exported.items()} != {14: VLEN, 15: VLEN}:
            raise ValueError(f"native cut lacks exactly two prehash vectors in group {group}")
        if any(producer in full and consumer not in full for producer, consumer in graph.memory):
            raise ValueError(f"packet memory effect escapes group {group}")
        by_group[group] = full, packet
    if sum(len(full) for full, _ in by_group.values()) != len(set().union(*(full for full, _ in by_group.values()))):
        raise ValueError("native group slot ownership overlaps")
    return by_group


def native_dispatch_replay(baseline, emitted, seeds):
    """Count the actual native splice and verify both visible memory frames."""
    report = []
    saved = random.getstate()
    try:
        for machine_module in (frozen_problem, problem):
            for seed in seeds:
                random.seed(seed)
                tree = machine_module.Tree.generate(10)
                inputs = machine_module.Input.generate(tree, 256, 16)
                memory = machine_module.build_mem_image(tree, inputs)
                expected = list(machine_module.reference_kernel2(memory.copy()))[-1]
                measurements, opcode_counts = [], []
                for label, code in (("baseline", baseline), ("emitted", emitted)):
                    visits, opcodes = [], Counter()

                    class Machine(machine_module.Machine):
                        def step(self, bundle, core):
                            if len(visits) >= len(code):
                                raise ValueError("native splice unexpectedly loops")
                            visits.append(bundle)
                            for engine in CAPACITY:
                                opcodes.update((engine, slot[0]) for slot in bundle.get(engine, ()))
                            super().step(bundle, core)

                    machine = Machine(memory, code, machine_module.DebugInfo({}))
                    machine.enable_pause = machine.enable_debug = False
                    machine.run()
                    if not memory_matches(machine.mem, expected, expected[5], expected[6], True):
                        raise ValueError("native splice output or frame differs")
                    measurements.append(
                        {
                            "image": label,
                            "cycles": machine.cycle,
                            **work(
                                (tick, e, i)
                                for tick, b in enumerate(visits)
                                for e in CAPACITY
                                for i in range(len(b.get(e, ())))
                            ),
                        }
                    )
                    opcode_counts.append(opcodes)
                before, after = opcode_counts
                report.append(
                    {
                        "header": memory[4],
                        "seed": seed,
                        "measurements": measurements,
                        "opcode_delta": {
                            f"{e}:{op}": after[e, op] - before[e, op]
                            for e, op in sorted(after.keys() | before.keys())
                            if after[e, op] != before[e, op]
                        },
                    }
                )
    finally:
        random.setstate(saved)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public861", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 123, 9241])
    parser.add_argument("--native", type=Path, nargs="*", default=[], help="portable or single-arm capture prefixes")
    parser.add_argument("--ownership", action="store_true", help="export disjoint cut authority")
    parser.add_argument("--woven-recipes", type=Path, help="verify the native late cut survives weaving")
    parser.add_argument(
        "--native-splice",
        nargs=2,
        type=Path,
        metavar=("BASELINE", "EMITTED"),
        help="replay the original and actual PR 196 images",
    )
    args = parser.parse_args()
    code = json.loads(args.public861.read_bytes())["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
    if digest != PINS[861]:
        raise ValueError("wrong public donor")
    choices = variants(code)
    reads = {
        pc: {
            base + lane
            for (engine, index), bases in rows.items()
            for base in bases
            for lane in range(VLEN if code[pc][engine][index][0] == "vstore" else 1)
        }
        for pc, rows in choices.items()
    }
    runs = [public_run(code, seed, choices, reads, export_ownership=args.ownership) for seed in args.seeds]
    groups = runs[0]["groups"]
    if any(row["groups"] != groups for row in runs):
        raise ValueError("public cover differs among the sampled paths")
    native = {}
    for prefix in args.native:
        raw_kernel = Path(f"{prefix}.kernel.json").read_bytes()
        kernel = json.loads(raw_kernel)
        raw_source = Path(f"{prefix}.ssa.json").read_bytes()
        source = json.loads(raw_source)
        graph = IssuedGraph(kernel, source)
        sites = native_cut(
            graph,
            sorted(
                {
                    region["group"]
                    for slot in graph.slots
                    if (region := graph.region(slot)).get("round") == 14 and region.get("kind") == "tree_access:gather"
                }
            ),
        )
        late_sites = set().union(*(sites[group][0] for group in groups))
        woven_disjoint = False
        if args.woven_recipes and prefix.name in ("7", "8"):
            recipe = json.loads((args.woven_recipes / f"header-{prefix.name}.json").read_bytes())
            woven_setup_delta(graph, kernel, source, recipe, fixed_cut(graph).retained - late_sites)
            woven_disjoint = True
        native[str(prefix)] = {
            "kernel_sha256": hashlib.sha256(raw_kernel).hexdigest(),
            "ssa_sha256": hashlib.sha256(raw_source).hexdigest(),
            "woven_late_slot_changes_disjoint": woven_disjoint,
            "cover_groups": groups,
            "packet": work(set().union(*(sites[group][1] for group in groups))),
            "through_r15_prehash": work(set().union(*(sites[group][0] for group in groups))),
            "per_group": {
                group: {"through_r15_prehash": work(fused), "packet": work(packet)}
                for group, (fused, packet) in sites.items()
            },
        }
    output = {"instruction_sha256": digest, "public_tape_sha256": digest, "public": runs, "native": native}
    if args.native_splice:
        baseline, emitted = [json.loads(path.read_bytes())["instrs"] for path in args.native_splice]
        output["native_dispatch"] = native_dispatch_replay(baseline, emitted, args.seeds)
        output["native_dispatch_input_sha256"] = [
            hashlib.sha256(path.read_bytes()).hexdigest() for path in args.native_splice
        ]
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
