"""Compare the warm packet implementations on identical frozen-machine entry states."""

import argparse
import json
from pathlib import Path
from random import Random

from scripts.public_kernel_archive import verify_program
from scripts.research import blind_reduced_kernel as blind
from scripts.research.literal_fragment import (
    FULL,
    HALF,
    ReplayMachine,
    memory_contract,
    sample,
    warm_packet,
    warm_word,
)
from scripts.research.reduced_exact import bundles, extract, solve
from solver.count_bounds.literal_fragment import compile_literal, evaluate


def donor_program(path, capacities):
    data = json.loads(Path(path).read_text())
    spec = json.loads(Path(__file__).with_name("reduced_880_even.json").read_text())
    verify_program(data, {"program_sha256": spec["program_sha256"]})
    operations, edges = extract(data["instrs"], spec)
    mapping = {
        **{742 + i: i for i in range(15)},
        **{16 + i: 15 + i for i in range(8)},
        **{914 + i: 23 + i for i in range(8)},
        **{570 + 2 * i: 31 + 2 * i for i in range(4)},
        **{894 + 2 * i: 32 + 2 * i for i in range(4)},
    }
    touched = {word for op in operations for word in op["reads"] | op["writes"]}
    if touched != mapping.keys() or set(mapping.values()) != set(range(39)):
        raise ValueError("donor compaction must bijectively preserve all 39 scratch words")
    # Only scratch operands occur in the pinned nine-operation fragment.
    compact = [{**op, "slot": (op["slot"][0], *(mapping[word] for word in op["slot"][1:]))} for op in operations]
    schedule = solve(operations, edges, capacities, 10)
    if schedule["status"] != "OPTIMAL":
        raise ValueError(f"donor schedule did not close: {schedule['status']}")
    return bundles(compact, schedule["times"])


def programs(path, capacities, profile):
    fragment, ports, size = warm_word()
    packet_fragment, _, _ = warm_packet()
    kernel = blind.warm_packet()
    result, plan = blind.schedule(kernel, capacities, 10, workers=1)
    if result["status"] != "OPTIMAL":
        raise ValueError(f"{profile} optimized schedule did not close: {result['status']}")
    layout = blind.warm_layout(
        pointer=ports["p0"], state=ports["s0"], predicate=ports["b0"], parent_xor=ports["x0"], child=ports["c0"]
    )
    optimized, _, _ = blind.compile_bundles(
        kernel,
        plan,
        capacities,
        result["cycles"],
        layout=layout,
        scratch_budget=size,
    )
    code = {
        "reference": compile_literal(fragment, ports, size, capacities),
        "packetized_reference": compile_literal(packet_fragment, ports, size, capacities),
        "optimized": optimized,
    }
    if path is not None:
        code["donor"] = donor_program(path, capacities)
    return fragment, ports, code


def check_case(fragment, ports, code, entry, memory, seed):
    expected, _ = evaluate(fragment, entry, memory)
    oracle = {
        **{f"x{i}": entry[f"s{i}"] ^ memory[entry[f"p{i}"] + 2] for i in range(4)},
        **{f"c{i}": memory[entry[f"p{i}"] + entry[f"b{i}"]] for i in range(4)},
    }
    if expected != oracle:
        raise ValueError(f"literal semantic reference disagrees with the oracle at seed {seed}")
    rng = Random(f"warm scratch {seed}")
    initial = [rng.getrandbits(32) for _ in range(39)]
    for word in fragment.inputs:
        initial[ports[word]] = entry[word]
    frame, payloads = memory_contract("warm-word", ports, initial, memory)
    padded_memory = memory.copy()
    for address in frame.readable - frame.read_addresses:
        padded_memory[address] ^= 0xFFFFFFFF
    for image in (memory, padded_memory):
        for name, program in code.items():
            machine = ReplayMachine(image, program, len(initial))
            machine.cores[0].scratch[:] = initial
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            frame.check_accesses(machine.accesses)
            frame.check(image, machine.mem, payloads)
            actual = {word: machine.cores[0].scratch[ports[word]] for word in fragment.outputs}
            if actual != oracle:
                raise ValueError(f"{name} scratch output differs at seed {seed}: {actual} != {oracle}")
            reads = {address for loads, _ in machine.accesses for address in loads}
            expected_reads = frame.read_addresses
            if name != "reference":
                expected_reads |= frame.readable
            if reads != expected_reads:
                raise ValueError(f"{name} read footprint differs at seed {seed}")
            if machine.cycle != len(program):
                raise ValueError(f"{name} did not execute all {len(program)} bundles")


def compare(path, cases):
    if cases < 1:
        raise ValueError("cases must be positive")
    result = {}
    for profile, capacities in (("full", FULL), ("half", HALF)):
        fragment, ports, code = programs(path, capacities, profile)
        for name, program in code.items():
            if any(len(slots) > capacities[engine] for bundle in program for engine, slots in bundle.items()):
                raise ValueError(f"{name} exceeds the {profile} issue capacities")
        for seed in range(cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            check_case(fragment, ports, code, entry, memory, seed)
        result[profile] = {name: len(program) for name, program in code.items()}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("donor_tape", nargs="?", type=Path, help="optional pinned local donor capture")
    parser.add_argument("--cases", type=int, default=4096)
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    print(compare(args.donor_tape, args.cases))


if __name__ == "__main__":
    main()
