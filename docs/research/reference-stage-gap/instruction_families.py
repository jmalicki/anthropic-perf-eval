"""Compare issued address instructions and their reaching operands on the frozen machine."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from compare import SEEDS, program
from scripts import lane_role_attribution as roles

NATIVE = "5c09684d7d2f5b400a3518946e75f515368226a09d1243e9d156dff4b0d49b02"


def source(graph, node):
    kind = graph.kind[node]
    if kind not in ("alu", "valu", "load", "flow"):
        return kind
    opcode = graph.info[node][4]
    if kind == "load":
        for parent, edge in graph.preds[node]:
            if edge == roles.DATA and graph.kind[parent] == "store":
                return f"{opcode} from {graph.info[parent][5]}"
    return opcode


def sample(tape, seed):
    machine, layout, values = roles.run(tape, seed)
    classified, _ = roles.classify(machine, layout, values)
    counts = Counter()
    direct_issues = defaultdict(set)
    reloads = defaultdict(set)
    writers = defaultdict(set)
    stored_sources = Counter()
    stages = Counter()
    arithmetic = Counter()
    for node, (role, level, opcode, engine, *_) in classified.items():
        arithmetic[role] += 1
        if role == "index/address":
            stages[str(level)] += 1
            inputs = [source(machine.g, parent) for parent, _ in machine.g.preds[node]]
            counts[(str(level), engine, opcode, tuple(inputs))] += 1
            for position, (parent, _) in enumerate(machine.g.preds[node]):
                graph = machine.g
                if graph.kind[parent] in ("flow", "alu", "valu", "load"):
                    key = (str(level), opcode, position, source(graph, parent))
                    direct_issues[key].add((graph.kind[parent], graph.info[parent][5]))
                if graph.kind[parent] != "load":
                    continue
                data = [n for n, edge in graph.preds[parent] if edge == roles.DATA]
                if len(data) != 1 or graph.kind[data[0]] != "store":
                    continue
                store = data[0]
                key = (str(level), opcode, position, graph.info[store][5])
                reloads[key].add(graph.info[parent][5])
                writers[key].add(graph.info[store][6])
                (payload,) = [n for n, edge in graph.preds[store] if edge == roles.DATA]
                stored_sources[key, source(graph, payload)] += 1
    protected = sum(machine.mem[addr] != value for addr, value in enumerate(initial_prefix(seed)))
    return {
        "seed": seed,
        "cycles": machine.cycle,
        "slots": machine.issued,
        "arithmetic_lanes": sum(arithmetic.values()),
        "roles": dict(sorted(arithmetic.items())),
        "address_by_round": dict(sorted(stages.items())),
        "changed_header_or_tree_words": protected,
        "direct_producer_issues": [
            {"round": level, "opcode": op, "operand": pos, "source": src, "distinct_issues": len(issues)}
            for (level, op, pos, src), issues in sorted(direct_issues.items())
        ],
        "reloaded_operands": [
            {
                "round": level,
                "opcode": op,
                "operand": pos,
                "writer": writer,
                "distinct_load_issues": len(reloads[key]),
                "distinct_store_issues": len(writers[key]),
                "payload_sources": {src: n for (k, src), n in sorted(stored_sources.items()) if k == key},
            }
            for key in sorted(reloads)
            for level, op, pos, writer in [key]
        ],
        "address_families": [
            {"round": level, "engine": engine, "opcode": opcode, "inputs": inputs, "lanes": count}
            for (level, engine, opcode, inputs), count in sorted(counts.items())
        ],
    }


def initial_prefix(seed):
    # Reproduce exactly the frozen input used by lane_role_attribution.run.
    import random

    random.seed(seed)
    tree = roles.fp.Tree.generate(10)
    inputs = roles.fp.Input.generate(tree, 256, 16)
    memory = roles.fp.build_mem_image(tree, inputs)
    return memory[: memory[5]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path, help="883-cycle native tape from the gather choice study")
    parser.add_argument("cache", type=Path, help="public kernel cache directory")
    args = parser.parse_args()
    manifest = Path(__file__).resolve().parents[1] / "public-kernels" / "manifest.json"
    sources = {"native": (args.native, NATIVE)}
    for label, record in sorted(json.loads(manifest.read_text())["kernels"].items()):
        sources[label] = (args.cache / f"{label}.kernel.json", record["program_sha256"])
    result = {}
    for label, (path, digest) in sources.items():
        tape = program(path, digest)
        result[label] = {"sha256": digest, "samples": [sample(tape, seed) for seed in SEEDS]}
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
