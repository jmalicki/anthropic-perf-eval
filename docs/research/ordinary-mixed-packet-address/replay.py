"""Compare ordered SSA and both physical schedules on symbolic input words."""

import argparse
from collections import Counter
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from solver.memory_contract.benchmark import HEADER_SHAPE_FIELDS, perfect_tree_shape
from verification.kernel_dataflow import _execute, _WrittenMemory, normalize_ssa_placement, ssa_values
from verification.memory_alias import AliasTerms


def execute(tape, terms, header):
    memory = _WrittenMemory(terms, header)
    scratch = [terms.const(0)] * SCRATCH_SIZE
    loads, stores = Counter(), Counter()

    def load(address):
        value = memory.load(address)
        loads[address, value] += 1
        return value

    for bundle in tape:
        writes, pending = {}, []
        for engine, slots in bundle.items():
            for slot in slots:
                if engine == "store":
                    for lane in range(VLEN if slot[0] == "vstore" else 1):
                        address = terms.store_lane_address(scratch[slot[1]], lane)
                        value = scratch[slot[2] + lane]
                        pending.append((address, value))
                        stores[address, value] += 1
                elif engine != "debug":
                    result = _execute(terms, scratch.__getitem__, engine, slot, load)
                    if result is not None:
                        destinations, values, _ = result
                        assert not set(destinations) & writes.keys()
                        writes.update(zip(destinations, values))
        for address, value in pending:
            memory.store(address, value)
        for address, value in writes.items():
            scratch[address] = value
    return memory, loads, stores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("original", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    original = json.loads(args.original.read_text())
    result = json.loads(args.result.read_text())
    config = perfect_tree_shape(*(original[key] for key in ("forest_height", "batch_size", "rounds")))
    prefix = tuple(config[key] for key in HEADER_SHAPE_FIELDS)
    ssa = normalize_ssa_placement(json.loads(args.ssa.read_text()))
    receipts = {}
    for words in (7, 8):
        index = words + config["n_nodes"]
        values = index + config["batch_size"]
        header = prefix + (words, index, values) + ((values + config["batch_size"],) if words == 8 else ())
        terms = AliasTerms()
        reference = _WrittenMemory(terms, header)
        ssa_values(ssa, terms, reference)
        baseline = execute(original["instrs"], terms, header)
        transformed = execute(result["instrs"], terms, header)
        assert baseline[1:] == transformed[1:]
        for memory, loads, stores in (baseline, transformed):
            touched = reference.written | memory.written
            assert all(reference.load(terms.const(word)) == memory.load(terms.const(word)) for word in touched)
        receipts[words] = {"words": len(touched), "loads": sum(loads.values()), "stores": sum(stores.values())}
    print(json.dumps(receipts, indent=2))


if __name__ == "__main__":
    main()
