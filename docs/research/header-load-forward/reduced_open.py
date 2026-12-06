"""Prove original, forwarded and open reduced schedules, then replay their physical tapes."""

from collections import defaultdict
import json
import random

from ortools.sat.python import cp_model

import problem
from upstream.tests import frozen_problem


HORIZON = 8
CAPACITY = {"alu": 12, "load": 2, "store": 2}
ARMS = ("original", "forced", "open")


def solve(contended, scratch_words, arm):
    model = cp_model.CpModel()
    forward = model.new_bool_var("forward")
    if arm != "open":
        model.add(forward == int(arm == "forced"))
    mandatory = model.new_constant(1)
    engines = {
        "header": "load",
        "five": "load",
        "reload": "load",
        "address": "alu",
        "payload": "load",
        "output": "store",
    }
    if contended:
        engines.update(offset="load", scalar="load", write_back="store")
    time = {op: model.new_int_var(0, HORIZON - 1, op) for op in engines}
    present = {"five": ~forward, "reload": ~forward}

    def active(op):
        return present.get(op, mandatory)

    by_engine = defaultdict(list)
    for op, engine in engines.items():
        by_engine[engine].append(model.new_optional_fixed_size_interval_var(time[op], 1, active(op), op))
        if op in present:
            model.add(time[op] == 0).only_enforce_if(~active(op))
    for engine, intervals in by_engine.items():
        model.add_cumulative(intervals, [1] * len(intervals), CAPACITY[engine])

    def before(producer, reader, *, when=mandatory, latency=1):
        model.add(time[producer] + latency <= time[reader]).only_enforce_if(when)

    before("five", "reload", when=~forward)
    before("header", "address")
    before("address", "payload")
    before("payload", "output")
    before("reload", "output", when=~forward)
    if contended:
        before("offset", "address")
        before("address", "scalar")
        before("scalar", "write_back")
        before("payload", "write_back", latency=0)

    # Model the exact static physical homes. Each result occupies its entire
    # span from its write phase through consumption at the last read phase.
    clock_intervals, scratch_intervals, addresses = [], [], {}

    def allocate(op, width, readers):
        address = addresses[op] = model.new_int_var(1, scratch_words - width, f"{op}_scratch")
        last = model.new_int_var(0, HORIZON - 1, f"{op}_last_read")
        model.add_max_equality(last, readers)
        end = model.new_int_var(1, 2 * HORIZON - 1, f"{op}_end")
        size = model.new_int_var(1, 2 * HORIZON - 2, f"{op}_lifetime")
        model.add(end == 2 * last + 1)
        clock_intervals.append(model.new_optional_interval_var(2 * time[op] + 1, size, end, active(op), op))
        scratch_intervals.append(model.new_optional_fixed_size_interval_var(address, width, active(op), op))

    header_store_reader = model.new_int_var(0, HORIZON - 1, "header_store_reader")
    model.add(header_store_reader == time["output"]).only_enforce_if(forward)
    model.add(header_store_reader == 0).only_enforce_if(~forward)
    allocate("header", 8, [time["address"], header_store_reader])
    allocate("five", 1, [time["reload"]])
    allocate("reload", 1, [time["output"]])
    address_readers = [time["payload"]]
    if contended:
        address_readers.extend((time["scalar"], time["write_back"]))
        allocate("offset", 1, [time["address"]])
        allocate("scalar", 1, [time["write_back"]])
    allocate("address", 1, address_readers)
    allocate("payload", 8, [time["output"]])
    model.add_no_overlap_2d(clock_intervals, scratch_intervals)

    final = model.new_int_var(0, HORIZON - 1, "last")
    model.add_max_equality(final, list(time.values()))
    model.minimize(final + 1)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1
    status = solver.solve(model)
    result = {
        "arm": arm,
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
    }
    if status == cp_model.INFEASIBLE:
        return result
    assert status == cp_model.OPTIMAL

    def reg(op):
        return solver.value(addresses[op])

    cycles = int(solver.objective_value)
    chosen = solver.boolean_value(forward)
    tape = [defaultdict(list) for _ in range(cycles)]
    slots = {
        "header": ("vload", reg("header"), 0),
        "five": ("const", reg("five"), 5),
        "reload": ("load", reg("reload"), reg("five")),
        "address": ("+", reg("address"), reg("header") + 6, reg("offset") if contended else 0),
        "payload": ("vload", reg("payload"), reg("address")),
        "output": ("vstore", reg("header") + 5 if chosen else reg("reload"), reg("payload")),
    }
    if contended:
        slots.update(
            offset=("const", reg("offset"), 1),
            scalar=("load", reg("scalar"), reg("address")),
            write_back=("store", reg("address"), reg("scalar")),
        )
    for op, engine in engines.items():
        if op not in present or not chosen:
            tape[solver.value(time[op])][engine].append(slots[op])
    replay(tape, int(contended), cycles)
    return result | {
        "cycles": cycles,
        "bound": int(solver.best_objective_bound),
        "forwarded": chosen,
        "tape": [{engine: slots for engine, slots in bundle.items()} for bundle in tape],
    }


def replay(tape, offset, cycles):
    for abi, simulator in ((7, frozen_problem), (8, problem)):
        for seed in (123, 9241):
            rng = random.Random(seed)
            memory = [rng.getrandbits(32) for _ in range(abi + 32)]
            indices = abi + 1
            values = indices + 8
            memory[4:7] = [abi, indices, values]
            expected = memory[:]
            expected[indices : indices + 8] = memory[values + offset : values + offset + 8]
            machine = simulator.Machine(memory, tape, simulator.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            assert machine.mem == expected and machine.cycle == cycles


def main():
    cases = [
        ("load_contention", True, 32, (5, 4, 4)),
        ("scratch_pressure", False, 16, (4, None, 4)),
        ("scratch_relaxed", False, 32, (4, 4, 4)),
    ]
    for name, contended, scratch, expected in cases:
        arms = [solve(contended, scratch, arm) for arm in ARMS]
        assert tuple(result.get("cycles") for result in arms) == expected
        print(json.dumps({"case": name, "scratch_words": scratch, "arms": arms}))


if __name__ == "__main__":
    main()
