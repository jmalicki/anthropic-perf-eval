"""Trace the physical origins of both arm packets of each executed vector select."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from compare import SEEDS, program
from scripts import lane_role_attribution as roles


def packet_source(graph, words):
    """Follow exact copies through broadcasts and through the memory data edge."""
    definitions = set()
    origins = Counter()
    for word in words:
        node = word
        kind = graph.kind[node]
        if kind == "load":
            stored = next(p for p, edge in graph.preds[node] if edge == roles.DATA)
            origin = "load of stored word" if graph.kind[stored] == "store" else "load of initial word"
        elif kind in ("alu", "valu", "flow"):
            origin = graph.info[node][4]
        else:
            origin = kind
        origins[origin] += 1
        while graph.kind[node] in ("load", "store") or (
            graph.kind[node] == "valu" and graph.info[node][4] == "vbroadcast"
        ):
            node = next(p for p, edge in graph.preds[node] if edge == roles.DATA)
        definitions.add(node)
    kind = next(iter(origins)) if len(origins) == 1 else "mixed"
    shape = ", ".join(f"{n} {k}" for k, n in sorted(origins.items()))
    return kind, definitions, shape


def sample(tape, seed):
    machine, layout, _ = roles.run(tape, seed)
    graph = machine.g
    selects = defaultdict(list)
    for node, kind in enumerate(graph.kind):
        if kind == "flow" and graph.info[node][4] == "vselect":
            selects[graph.info[node][5]].append(node)
    sources = Counter()
    uniform_sources = Counter()
    arm_width = Counter()
    mixed_uniform = Counter()
    mixed_loads = Counter()
    mixed_root_nodes = set()
    mixed_load_issues = set()
    mixed_store_issues = defaultdict(set)
    transferred_by_opcode = defaultdict(set)
    transferred_words = defaultdict(set)
    window_offsets = Counter()
    store_regions = defaultdict(set)
    for nodes in selects.values():
        assert len(nodes) == roles.VLEN
        arms = [tuple(p for p, edge in graph.preds[n] if edge == roles.DATA) for n in nodes]
        assert all(len(pair) == 2 for pair in arms)
        for position, words in enumerate(zip(*arms)):
            kind, definitions, shape = packet_source(graph, words)
            width = len(definitions)
            sources[kind] += 1
            arm_width[width] += 1
            if width != 1:
                continue
            uniform_sources[kind] += 1
            if kind != "mixed":
                continue
            mixed_uniform[shape] += 1
            mixed_root_nodes.update(definitions)
            loads = {graph.info[w][5] for w in words if graph.kind[w] == "load"}
            mixed_load_issues.update(loads)
            mixed_loads[len(loads)] += 1
            if len(loads) == 1 and sum(graph.kind[w] == "load" for w in words) == 7:
                first_load = next(w for w in words if graph.kind[w] == "load")
                pc, eng, slot = graph.info[first_load][:3]
                select_pc, _, select_slot = graph.info[nodes[0]][:3]
                select_base = tape[select_pc]["flow"][select_slot][3 + position]
                load = tape[pc][eng][slot]
                if load[0] != "vload":
                    raise ValueError("seven lanes traced to one non-vector load")
                window_offsets[select_base - load[1]] += 1
            for w in words:
                node = w
                while node not in definitions:
                    engine = graph.kind[node]
                    info = graph.info[node]
                    if engine == "store":
                        opcode, issue = info[5:7]
                        transferred_words[layout(info[1])].add(info[1])
                    else:
                        opcode, issue = info[4:6]
                    transferred_by_opcode[opcode].add(issue)
                    node = next(p for p, edge in graph.preds[node] if edge == roles.DATA)
            for w in words:
                if graph.kind[w] == "load":
                    writer = next(p for p, edge in graph.preds[w] if edge == roles.DATA)
                    if graph.kind[writer] == "store":
                        written = graph.info[writer]
                        mixed_store_issues[written[5]].add(written[6])
                        store_regions[layout(written[1])].add(written[1])
    store_footprint = defaultdict(set)
    for node, kind in enumerate(graph.kind):
        if kind == "store":
            _, addr, _, _, _, opcode, issue = graph.info[node]
            if issue in mixed_store_issues.get(opcode, ()):
                store_footprint[layout(addr)].add(addr)
    return {
        "cycles": machine.cycle,
        "vselect": len(selects),
        "arm_source": dict(sorted(sources.items())),
        "mixed_one_definition_packets": dict(sorted(mixed_uniform.items())),
        "mixed_one_definition_origin_words_by_engine": dict(
            sorted(Counter(graph.kind[n] for n in mixed_root_nodes).items())
        ),
        "mixed_one_definition_distinct_load_issues": len(mixed_load_issues),
        "mixed_one_definition_distinct_immediate_store_issues": {
            k: len(v) for k, v in sorted(mixed_store_issues.items())
        },
        "full_footprint_of_immediate_store_issues": {k: len(v) for k, v in sorted(store_footprint.items())},
        "mixed_one_definition_all_copy_issues": {k: len(v) for k, v in sorted(transferred_by_opcode.items())},
        "mixed_one_definition_all_copy_store_words": {k: len(v) for k, v in sorted(transferred_words.items())},
        "mixed_one_definition_stored_words_by_region": {r: len(v) for r, v in sorted(store_regions.items())},
        "seven_load_lanes_select_base_minus_load_base": dict(sorted(window_offsets.items())),
        "mixed_one_definition_load_issues_per_arm": dict(sorted(mixed_loads.items())),
        "one_definition_source": dict(sorted(uniform_sources.items())),
        "number_of_distinct_arm_definitions": dict(sorted(arm_width.items())),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="local public-kernels directory")
    args = parser.parse_args()
    research = Path(__file__).resolve().parents[1]
    manifest = json.loads((research / "public-kernels/manifest.json").read_bytes())["kernels"]
    tapes = {k: (args.cache / f"{k}.kernel.json", v["program_sha256"]) for k, v in manifest.items()}
    tapes["native889"] = (
        research / "dual16-anchor-supply/pooled-889.json.gz",
        "ff4f57c1c88cbadee419d838be1406b5d1322ed1a4e75625c4da38294c7971ae",
    )
    result = {}
    for name, (path, digest) in sorted(tapes.items()):
        tape = program(path, digest)
        result[name] = {"digest": digest, "seeds": {seed: sample(tape, seed) for seed in SEEDS}}
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
