"""Select and schedule two equivalent packet-address implementations on independent vectors."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model

from upstream.tests import frozen_problem as machine

WORD = (1 << 32) - 1


def solve(case, forced, budget, resource_bounds):
    # Live inputs are the high hash, its already consumed predicate, the low hash,
    # and two independent address bases. Other users consume useful output vectors.
    regs = {
        name: i * 8
        for i, name in enumerate(
            ("high", "bit", "low", "parent", "base", "one", "two", "neg2", "step", "a", "b", "coef", "scaled")
        )
    }
    ops = []

    def op(arm, engine, opcode, dest, *inputs):
        if dest not in regs:
            regs[dest] = 8 * len(regs)
        ops.append((arm, engine, opcode, dest, inputs))

    op("both", "valu", "&", "low_bit", "low", "one")
    op("original", "flow", "vselect", "bias", "bit", "a", "b")
    op("original", "valu", "multiply_add", "delta", "low_bit", "step", "bias")
    op("original", "valu", "+", "record", "parent", "delta")
    op("original", "valu", "multiply_add", "exit", "delta", "scaled", "base")
    op("signed", "valu", "|", "high_signed", "high", "neg2")
    op("signed", "valu", "multiply_add", "digit", "high_signed", "two", "low_bit")
    op("signed", "valu", "multiply_add", "record", "digit", "step", "parent")
    op("signed", "valu", "multiply_add", "exit", "digit", "coef", "base")
    if case == "independent_selects":
        for i in range(5):
            op("both", "flow", "vselect", f"out{i}", "bit", f"val{i}", f"other{i}")
    elif case == "independent_fmas":
        for i in range(20):
            op("both", "valu", "multiply_add", f"out{i}", f"val{i}", "low", f"other{i}")
    else:
        raise ValueError(case)
    for _, _, _, _, inputs in ops:
        for src in inputs:
            if src not in regs:
                regs[src] = 8 * len(regs)
    model = cp_model.CpModel()
    mode = model.new_bool_var("signed")
    if forced != "open":
        model.add(mode == int(forced == "signed"))
    finish = model.new_int_var(1, len(ops), "cycles")
    ends = {}
    ticks = []
    pools = {"valu": [], "flow": []}
    for i, (arm, engine, _, dest, inputs) in enumerate(ops):
        start = model.new_int_var(0, len(ops) - 1, f"issue{i}")
        ticks.append(start)
        gate = {"both": None, "signed": mode, "original": ~mode}[arm]
        if gate is None:
            interval = model.new_fixed_size_interval_var(start, 1, f"slot{i}")
        else:
            interval = model.new_optional_fixed_size_interval_var(start, 1, gate, f"slot{i}")
        pools[engine].append(interval)
        for src in inputs:
            prior = ends.get((arm, src), ends.get(("both", src)))
            if prior is not None:
                row = model.add(start >= prior)
                if gate is not None:
                    row.only_enforce_if(gate)
        row = model.add(finish >= start + 1)
        if gate is not None:
            row.only_enforce_if(gate)
        ends[arm, dest] = start + 1
    for engine, intervals in pools.items():
        capacity = machine.SLOT_LIMITS[engine]
        model.add_cumulative(intervals, [1] * len(intervals), capacity)
        if resource_bounds:
            count = Counter(arm for arm, unit, *_ in ops if unit == engine)
            model.add(capacity * finish >= count["both"] + count["original"] * (1 - mode) + count["signed"] * mode)
    model.minimize(finish)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE) or (
        resource_bounds and solver.objective_value != solver.best_objective_bound
    ):
        raise ValueError(f"unclosed reduced model: {solver.status_name(status)}")
    chosen = "signed" if solver.value(mode) else "original"
    tape = [{} for _ in range(solver.value(finish))]
    for tick, (arm, engine, opcode, dest, inputs) in zip(ticks, ops, strict=True):
        if arm in ("both", chosen):
            tape[solver.value(tick)].setdefault(engine, []).append((opcode, regs[dest], *(regs[s] for s in inputs)))
    for seed in (123, 9241):
        run = machine.Machine([0] * 8, tape, machine.DebugInfo(scratch_map={}), n_cores=1)
        scratch = run.cores[0].scratch
        rng = random.Random(seed)
        for lane in range(8):
            hi, lo = rng.getrandbits(32), rng.getrandbits(32)
            h, l = lane // 2 % 2, lane % 2
            const = dict(
                high=hi & ~1 | h,
                low=lo & ~1 | l,
                bit=h,
                one=1,
                two=2,
                neg2=-2,
                step=-3,
                a=6,
                b=12,
                coef=-12,
                scaled=4,
                parent=rng.getrandbits(32),
                base=rng.getrandbits(32),
            )
            for name, addr in regs.items():
                scratch[addr + lane] = const.get(name, rng.getrandbits(32)) & WORD
        original = scratch.copy()
        run.run()
        for lane in range(8):

            def src(name):
                return original[regs[name] + lane]

            digit = 2 * src("bit") + (src("low") & 1) - 4
            expected = {"record": src("parent") - 3 * digit, "exit": src("base") - 12 * digit}
            for i in range(5 if case == "independent_selects" else 20):
                a, b = src(f"val{i}"), src(f"other{i}")
                expected[f"out{i}"] = (a if src("bit") else b) if case == "independent_selects" else a * src("low") + b
            if any(scratch[regs[key] + lane] != value & WORD for key, value in expected.items()):
                raise ValueError("physical output differs from its independent address or arithmetic contract")
        if run.cycle != len(tape):
            raise ValueError("machine cycle count differs")
    issues = Counter(e for bundle in tape for e, slots in bundle.items() for _ in slots)
    return dict(
        status=solver.status_name(status),
        branches=solver.num_branches,
        chosen=chosen,
        cycles=len(tape),
        bound=int(solver.best_objective_bound),
        issues=issues,
        budget=budget,
        deterministic_time=solver.response_proto.deterministic_time,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    results = {
        case: {
            kind: {arm: solve(case, arm, 1.0, strengthened) for arm in ("original", "signed", "open")}
            for kind, strengthened in (("cumulative", False), ("capacity_rows", True))
        }
        for case in ("independent_selects", "independent_fmas")
    }
    args.out.write_text(json.dumps(results, indent=2) + "\n")
