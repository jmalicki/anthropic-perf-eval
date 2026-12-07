"""Price immediate-address reuse on independently observable loads and stores."""

import argparse
from collections import Counter
from pathlib import Path
import json
import random

from ortools.sat.python import cp_model

import problem
from upstream.tests import frozen_problem


BATCH = 16
OFFSET = 6
WORD = (1 << 32) - 1
BUDGET = 0.25


def solve(offsets, arm):
    if sum(offsets) != OFFSET - BATCH:
        raise ValueError("different addresses cannot share the first definition")
    model = cp_model.CpModel()
    reuse = model.new_bool_var("reuse")
    if arm != "open":
        model.add(reuse == int(arm == "reuse"))
    finish = model.new_int_var(1, len(offsets) + 6, "finish")
    registers = {name: i for i, name in enumerate(("indices", "values", "offset", "out0", "out1"))}
    definitions = {}
    issued = []
    intervals = {engine: [] for engine in ("alu", "flow", "load", "store")}

    def op(engine, opcode, dest, inputs, active=None):
        if dest is not None:
            registers[dest] = len(registers)
        start = model.new_int_var(0, len(offsets) + 5, f"issue{len(issued)}")
        end = start + 1
        for operand in inputs:
            if operand in definitions:
                row = model.add(start >= definitions[operand])
                if active is not None:
                    row.only_enforce_if(active)
        row = model.add(finish >= end)
        if active is not None:
            row.only_enforce_if(active)
            interval = model.new_optional_fixed_size_interval_var(start, 1, active, f"slot{len(issued)}")
        else:
            interval = model.new_fixed_size_interval_var(start, 1, f"slot{len(issued)}")
        intervals[engine].append(interval)
        if dest is not None:
            definitions[dest] = end
        names = ((dest,) if dest is not None else ()) + inputs
        slot = (opcode, *(registers.get(name, name) for name in names))
        issued.append((engine, slot, start, active))

    op("alu", "+", "first_pointer", ("indices", "offset"))
    op("load", "load", "first_payload", ("first_pointer",))
    op("store", "store", None, ("out0", "first_payload"))
    last = "values"
    for i, delta in enumerate(offsets):
        pointer = f"original_pointer{i}"
        op("flow", "add_imm", pointer, (last, delta), ~reuse)
        last = pointer
    for pointer, active, name in ((last, ~reuse, "original_payload"), ("first_pointer", reuse, "reused_payload")):
        op("load", "load", name, (pointer,), active)
        op("store", "store", None, ("out1", name), active)
    for engine, jobs in intervals.items():
        model.add_cumulative(jobs, [1] * len(jobs), frozen_problem.SLOT_LIMITS[engine])
    model.minimize(finish)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = BUDGET
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        raise ValueError(solver.status_name(status))
    result = solver.value(finish)
    tape = [{} for _ in range(result)]
    for engine, slot, clock, active in issued:
        if active is None or solver.value(active):
            tape[solver.value(clock)].setdefault(engine, []).append(slot)
    for machine in (problem, frozen_problem):
        for seed in (123, 9241):
            rng = random.Random(seed)
            tree, indices, values = 7 + (machine is problem), 0, 0
            indices = tree + 31
            values = indices + BATCH
            memory = [rng.getrandbits(32) & WORD for _ in range(values + BATCH)]
            memory[:tree] = [5, 31, BATCH, 4, tree, indices, values] + ([len(memory)] if tree == 8 else [])
            expected = memory.copy()
            expected[values : values + 2] = [memory[indices + OFFSET]] * 2
            runner = machine.Machine(memory, tape, machine.DebugInfo({}), n_cores=1)
            for name, value in zip(
                ("indices", "values", "offset", "out0", "out1"),
                (indices, values, OFFSET, values, values + 1),
                strict=True,
            ):
                runner.cores[0].scratch[registers[name]] = value
            runner.run()
            if runner.mem != expected or runner.cycle != result:
                raise ValueError("physical replay differs from independent bank read contract")
    return dict(
        cycles=result,
        bound=int(solver.best_objective_bound),
        chosen="reuse" if solver.value(reuse) else "original",
        issues=dict(Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)),
        branches=solver.num_branches,
        deterministic_time=solver.response_proto.deterministic_time,
        budget=BUDGET,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    cases = {"direct": (-10,), "chained": (-3, -3, -4)}
    result = {
        case: {arm: solve(offsets, arm) for arm in ("original", "reuse", "open")} for case, offsets in cases.items()
    }
    assert all(result["direct"][arm]["cycles"] == 3 for arm in ("original", "reuse", "open"))
    assert [result["chained"][arm]["cycles"] for arm in ("original", "reuse", "open")] == [5, 3, 3]
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
