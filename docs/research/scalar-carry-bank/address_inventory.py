"""Census the SSA producers of the two fixed address arms at bank stores."""

import argparse
from collections import Counter
import json
from pathlib import Path


def inventory(ssa):
    ops = ssa["ssa_ops"]
    groups = {int(v): lanes for v, lanes in ssa["vector_group_lanes"].items()}
    owners = {lane: (vector, index) for vector, lanes in groups.items() for index, lane in enumerate(lanes)}
    defs = {op["dest"]: op for op in ops if op["dest"] is not None}

    def reg(src):
        v = src["VReg"]
        return v["id"], v["width"][0]

    def definition(v, width):
        return defs.get(f"v{v}_{width}")

    def route(v, width):
        op = definition(v, width)
        if width == "s" and v in owners:
            vector, _ = owners[v]
            owner = definition(vector, "v")
            if owner and owner["opcode"] == "vselect" and (op is None or op["id"] < owner["id"]):
                return route(vector, "v")
            return {vector}
        if op and op["opcode"] == "vselect":
            return set().union(*(route(*reg(src)) for src in op["srcs"][1:]))
        return {v}

    def setup(vector):
        op = definition(vector, "v")
        if op is None:
            for lane in groups[vector]:
                yield definition(lane, "s")
            return
        yield op
        if op["opcode"] == "+":
            # The translated sink is bank-vector + uniform displacement.
            for src in op["srcs"]:
                number, width = reg(src)
                if width == "v" and number in groups and not definition(number, width):
                    continue  # Already counted from the other select arm.
                broadcast = definition(number, width)
                if broadcast and broadcast["opcode"] == "vbroadcast":
                    yield broadcast
                    scalar = definition(*reg(broadcast["srcs"][0]))
                    if scalar:
                        yield scalar

    stores = [op for op in ops if op["opcode"] == "store" and op["source_info"]["tree_depth"] == 7]
    anchors = set().union(*(route(*reg(op["srcs"][0])) for op in stores))
    producers = {op["id"]: op for v in anchors for op in setup(v)}
    route_sources = {op["id"] for op in stores}
    reloads = [
        op
        for op in ops
        if op["opcode"] == "vload"
        and any(edge["kind"] == "raw" and edge["source"] in route_sources for edge in op.get("mem_deps", ()))
    ]
    base_producers = {
        op["id"]: op
        for load in reloads
        if (op := definition(*reg(load["srcs"][0]))) is not None
        and op["id"] not in producers
        and op["source_info"]["tree_depth"] == 7
    }
    earlier = dict(
        sorted(
            Counter(
                op["source_info"]["phase"] for op in producers.values() if op["source_info"]["tree_depth"] != 7
            ).items()
        )
    )
    return {
        "store_sites": len({op["source_info"]["group"] for op in stores}),
        "scalar_stores": len(stores),
        "distinct_fixed_vectors": len(anchors),
        "reload_base_only": len(base_producers),
        "earlier_phase_inputs": earlier,
        "vector_producers": dict(
            sorted(Counter(f"{op['engine']}:{op['opcode']}" for op in producers.values()).items())
        ),
    }


def compare_final_images(reference, candidate):
    from scripts.memory_contract_report import load
    from solver.memory_contract.benchmark import BENCHMARK, shape

    before, baseline = load(reference)
    after, changed = load(candidate)
    fields = ("forest_height", "batch_size", "rounds")
    dims = tuple(baseline[field] for field in fields)
    if dims != tuple(changed[field] for field in fields):
        raise ValueError("comparing different full benchmark shapes")
    case = shape(*dims)
    matched = []
    for abi in BENCHMARK.layouts:
        for seed in (123, 9241):
            entry = BENCHMARK.entry(abi, seed, case)
            expected, _ = BENCHMARK.execute(abi, list(entry), before)
            actual, _ = BENCHMARK.execute(abi, list(entry), after)
            if expected != actual:
                raise ValueError(f"different final memory for {abi}, seed {seed}")
            matched.append({"abi": abi, "seed": seed, "memory_words": len(actual)})
    return matched


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--reference", type=Path, help="compare the entire final image to this kernel")
    args = parser.parse_args()
    result = inventory(json.loads(args.source.read_bytes()))
    if args.reference:
        result["equal_final_images"] = compare_final_images(args.reference, args.source.with_name("kernel.json"))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
