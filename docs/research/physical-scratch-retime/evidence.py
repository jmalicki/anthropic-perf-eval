"""Prove the retimed memory image and bound the selected physical retiming family."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP, NON_SHIFTABLE, Graph, asap, heights, scratch_edges
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.retime_scratch import memory_chronology
from solver.memory_contract.benchmark import HEADER_SHAPE_FIELDS, perfect_tree_shape
from verification.kernel_dataflow import _WrittenMemory, _execute, normalize_ssa_placement, ssa_values
from verification.memory_alias import AliasTerms


def endpoint(ops, distances, width):
    """Upper-bound arithmetic in an endpoint, omitting other resources and cross-task precedences."""
    classes = Counter(
        (distance, op.engine, op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE)
        for distance, op in zip(distances, ops, strict=True)
        if distance < width and op.engine in {"alu", "valu"}
    )
    model = cp_model.CpModel()
    scalars, vectors = [[] for _ in range(width)], [[] for _ in range(width)]
    for (earliest, engine, shiftable), count in classes.items():
        scheduled = []
        for tick in range(earliest, width):
            if engine == "valu":
                vec = model.new_int_var(0, min(count, CAP["valu"]), "")
                vectors[tick].append(vec)
                scheduled.append(vec)
            if engine == "alu" or shiftable:
                demand = VLEN if shiftable else 1
                scalar = model.new_int_var(0, min(count, CAP["alu"] // demand), "")
                scalars[tick].append(demand * scalar)
                scheduled.append(scalar)
        model.add(sum(scheduled) <= count)
    for a, v in zip(scalars, vectors, strict=True):
        model.add(sum(a) <= CAP["alu"])
        model.add(sum(v) <= CAP["valu"])
    model.maximize(sum(sum(a) + VLEN * sum(v) for a, v in zip(scalars, vectors, strict=True)))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 0.1
    if solver.solve(model) != cp_model.OPTIMAL:
        raise ValueError("endpoint maximum was not proved")
    return {"maximum": int(solver.objective_value), "deterministic_time": solver.response_proto.deterministic_time}


def lower_bound(source, *, chronology, width=32):
    ops = checked_ops(source)
    weight = sum(1 if op.engine == "alu" else VLEN for op in ops if op.engine in {"alu", "valu"})
    capacity = CAP["alu"] + VLEN * CAP["valu"]
    if weight < 2 * width * capacity:
        raise ValueError("two disjoint endpoint windows require more compulsory source work")
    _, raw = scratch_edges(ops)
    edges = {edge: 1 for edge in raw}
    memory = memory_chronology(ops) if chronology else {}
    for edge, lag in memory.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    graph = Graph(ops, edges, len(memory), raw, memory)
    first = endpoint(ops, asap(graph), width)
    last = endpoint(ops, [depth - 1 for depth in heights(graph)], width)
    middle = weight - first["maximum"] - last["maximum"]
    return {
        "width": width,
        "weighted_arithmetic": weight,
        "memory_edges": len(memory),
        "startup": first,
        "drain": last,
        "floor": 2 * width + (middle + capacity - 1) // capacity,
    }


def evaluate(tape, terms, header):
    memory = _WrittenMemory(terms, header)
    scratch = [terms.const(0)] * SCRATCH_SIZE
    loads, stores = Counter(), Counter()

    def load(addr):
        value = memory.load(addr)
        loads[addr, value] += 1
        return value

    for bundle in tape["instrs"]:
        writes, stores_this_tick = {}, []
        for engine, slots in bundle.items():
            for slot in slots:
                if engine == "store":
                    for lane in range(VLEN if slot[0] == "vstore" else 1):
                        target = terms.store_lane_address(scratch[slot[1]], lane)
                        value = scratch[slot[2] + lane]
                        stores_this_tick.append((target, value))
                        stores[target, value] += 1
                else:
                    result = _execute(terms, scratch.__getitem__, engine, slot, load)
                    if result:
                        destinations, values, _ = result
                        if set(destinations) & writes.keys():
                            raise ValueError("ambiguous scratch writer")
                        writes.update(zip(destinations, values, strict=True))
        for addr, value in stores_this_tick:
            memory.store(addr, value)
        for addr, value in writes.items():
            scratch[addr] = value
    return memory, loads, stores


def prove_memory(schedule, source, result):
    shape = perfect_tree_shape(source["forest_height"], source["batch_size"], source["rounds"])
    prefix = tuple(shape[key] for key in HEADER_SHAPE_FIELDS)
    receipt = []
    for size in (7, 8):
        indices = size + shape["n_nodes"]
        values = indices + shape["batch_size"]
        header = prefix + (size, indices, values)
        if size == 8:
            header += (values + shape["batch_size"],)
        terms = AliasTerms()
        expected = _WrittenMemory(terms, header)
        ssa_values(normalize_ssa_placement(schedule), terms, expected)
        before, loads, stores = evaluate(source, terms, header)
        after, new_loads, new_stores = evaluate(result, terms, header)
        if loads != new_loads or stores != new_stores:
            raise ValueError("physical memory access terms differ")
        touched = expected.written | before.written | after.written
        if any(
            plane.load(terms.const(i)) != expected.load(terms.const(i)) for plane in (before, after) for i in touched
        ):
            raise ValueError("physical final memory differs from the source SSA")
        receipt.append({"header": size, "final_words": len(touched), "loads": loads.total(), "stores": stores.total()})
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "schedule", "result"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    source, schedule, result = (json.loads(path.read_bytes()) for path in (args.source, args.schedule, args.result))
    print(
        json.dumps(
            {
                "source": instruction_digest(source["instrs"]),
                "schedule_ssa_sha256": sha256(
                    json.dumps(schedule["ssa_ops"], sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
                "result": instruction_digest(result["instrs"]),
                "cycles": [len(source["instrs"]), len(result["instrs"])],
                "data_only": lower_bound(source, chronology=False),
                "postpass": lower_bound(source, chronology=True),
                "symbolic": prove_memory(schedule, source, result),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
