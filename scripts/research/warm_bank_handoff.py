"""Compare literal and optimized D5→D6 handoffs under one memory contract."""

import argparse
import json
from random import Random

from scripts.research import blind_reduced_kernel as optimized
from scripts.research.literal_fragment import ReplayMachine, bank_handoff, memory_contract, sample
from solver.count_bounds.literal_fragment import compile_literal
from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN


def compile_pair(profile):
    """Compile both programs for the optimized program's physical ports."""
    capacities = optimized.PROFILES[profile]
    kernel = optimized.bank_route(handoff=True)
    result, plan = optimized.schedule(kernel, capacities, 5, workers=1)
    if plan is None:
        raise ValueError(f"bank handoff scheduling failed with status {result['status']}")
    bundles, addresses, _ = optimized.compile_bundles(kernel, plan, capacities, result["cycles"])

    vectors = {
        "h": optimized.ROUTE_HASH,
        "l": optimized.LEFT_CHILD,
        "r": optimized.RIGHT_CHILD,
        "q": optimized.COVER,
        "x": kernel.outputs[0].value,
    }
    ports = {
        f"{prefix}{lane}": addresses[name, lane]
        for prefix, name in vectors.items()
        for lane in range(VLEN)
    }
    ports["base"] = addresses[optimized.BANK_ORIGIN, 0]
    fragment, _, _ = bank_handoff()
    literal = compile_literal(fragment, ports, SCRATCH_SIZE, capacities)
    return ports, {"literal": literal, "optimized": bundles}


def check_case(programs, ports, entry, memory, *, seed=0):
    """Use the entry ABI alone to determine the frame and expected values."""
    rng = Random(f"bank scratch {seed}")
    scratch = [rng.getrandbits(32) for _ in range(SCRATCH_SIZE)]
    for name, word in entry.items():
        scratch[ports[name]] = word
    frame, payloads = memory_contract("bank-handoff", ports, scratch, memory)
    expected = []
    for lane in range(VLEN):
        hashed = entry[f"h{lane}"]
        child = entry[f"r{lane}"] if hashed & 1 else entry[f"l{lane}"]
        expected.append(hashed ^ child)

    for name, program in programs.items():
        machine = ReplayMachine(memory, program, SCRATCH_SIZE)
        machine.cores[0].scratch[:] = scratch
        machine.run()
        actual = [machine.cores[0].scratch[ports[f"x{lane}"]] for lane in range(VLEN)]
        if actual != expected:
            raise ValueError(f"{name} handoff scratch output differs: {actual} != {expected}")
        frame.check(memory, machine.mem, payloads)
        frame.check_accesses(machine.accesses)
        if machine.cycle != len(program):
            raise ValueError(f"{name} handoff did not execute all {len(program)} bundles")


def run(profile, cases):
    if cases < 1:
        raise ValueError("cases must be positive")
    ports, programs = compile_pair(profile)
    fragment, _, _ = bank_handoff()
    for seed in range(cases):
        entry, memory = sample("bank-handoff", fragment.inputs, seed)
        check_case(programs, ports, entry, memory, seed=seed)
    return {
        name: {
            "cycles": len(program),
            "issues": {
                engine: sum(len(bundle.get(engine, ())) for bundle in program)
                for engine in optimized.PROFILES[profile]
            },
        }
        for name, program in programs.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=4096)
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    print(json.dumps({profile: run(profile, args.cases) for profile in optimized.PROFILES}, indent=2))


if __name__ == "__main__":
    main()
