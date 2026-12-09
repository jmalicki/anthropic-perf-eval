"""Compare affine displacement choices with a small independent issue model.

Replay each solved calendar with disjoint allocated scratch and simultaneous
bundle reads. The native compiler and allocator are exercised by Rust tests.
"""

import collections
import random
from dataclasses import dataclass
from ortools.sat.python import cp_model

MASK = 2**32 - 1
VLEN = 8
CAP = {"load": 2, "valu": 6, "alu": 12, "flow": 1, "store": 2}


@dataclass
class Op:
    engine: str
    kind: str
    inputs: tuple
    width: int
    imm: int = 0
    activation: tuple = ()


def build_graph(groups, shared, nested, tail):
    ops = []

    def op(engine, kind, refs=(), width=1, imm=0, activation=()):
        ops.append(Op(engine, kind, tuple(refs), width, imm, activation))
        return len(ops) - 1

    lit = lambda k: op("load", "const", imm=k)
    base = op("load", "load", imm=0)
    origin = op("load", "load", imm=1)
    delta = op("valu", "broadcast", [lit(27)], 8)
    factor = op("valu", "broadcast", [lit(-11)], 8)

    def intercepts(c):
        a = op("alu", "add", [origin, lit(MASK - 2 + c)])
        b = op("alu", "add", [origin, lit(-19 - c)])
        af = op("alu", "sub", [a, base])
        bf = op("alu", "sub", [base, b])
        return [op("valu", "broadcast", [f], 8) for f in (af, bf)]

    original = intercepts(0)
    folded = {sign: intercepts(sign * 27 * -11) for sign in (-1, 1)}
    outputs = []
    for g in range(groups):
        offset = (2 * g + 1) * VLEN
        value = op("load", "load", width=8, imm=offset)
        predicate = op("load", "load", width=8, imm=offset + 8)
        for _ in range(tail):
            value = op("valu", "fma", [value, factor, factor], 8)
        sign = 1 if g & 1 else -1
        trans = op("valu", "add" if sign == 1 else "sub", [value, delta], 8)
        branches = []
        for is_folded, bias in enumerate([original, folded[sign]]):
            select = op("flow", "select", [predicate, *bias], 8)
            inner = op("valu", "fma", [predicate, factor, select], 8) if nested else select
            out = op("valu", "fma", [value if is_folded else trans, factor, inner], 8)
            branches.append(op("store", "store", [out], 0, 128 + 8 * g, (g, is_folded)))
        outputs.extend(branches)
        if shared:
            outputs.append(op("store", "store", [trans], 0, 192 + 8 * g))
            outputs.append(op("store", "store", [original[0]], 0, 256 + 8 * g))
    return ops, outputs


def schedule(ops, outputs, groups, mode):
    model = cp_model.CpModel()
    choice = [model.new_bool_var(f"fold{g}") for g in range(groups)]
    if mode != "open":
        for var in choice:
            model.add(var == int(mode == "forced"))
    active = [model.new_bool_var(f"use{i}") for i in range(len(ops))]
    dates = [model.new_int_var(0, 60, f"t{i}") for i in range(len(ops))]
    consumers = collections.defaultdict(list)
    cap = collections.defaultdict(list)
    done = model.new_int_var(1, 61, "done")
    for i, inst in enumerate(ops):
        cap[inst.engine].append(model.new_optional_fixed_size_interval_var(dates[i], 1, active[i], f"op{i}"))
        for r in inst.inputs:
            consumers[r].append(active[i])
            model.add(dates[i] >= dates[r] + 1).only_enforce_if(active[i])
        model.add(dates[i] < done).only_enforce_if(active[i])
    for i, inst in enumerate(ops):
        if i not in outputs:
            if consumers[i]:
                model.add_max_equality(active[i], consumers[i])
            else:
                model.add(active[i] == 0)
        elif inst.activation:
            g, arm = inst.activation
            model.add(active[i] == (choice[g] if arm else 1 - choice[g]))
        else:
            model.add(active[i] == 1)
    for engine, slots in cap.items():
        model.add_cumulative(slots, [1] * len(slots), CAP[engine])
    model.minimize(done)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 0.3
    status = solver.solve(model)
    assert status in (cp_model.OPTIMAL, cp_model.FEASIBLE), solver.response_stats()
    return (
        solver,
        status,
        [
            [solver.value(v) for v in choice],
            [(solver.value(t), i) for i, t in enumerate(dates) if solver.value(active[i])],
        ],
    )


def replay(ops, calendar, memory):
    scratch, addresses = [], []
    for op in ops:
        addresses.append(len(scratch))
        scratch += [0] * op.width
    assert len(scratch) <= 1536
    bundles = collections.defaultdict(list)
    for time, i in sorted(calendar):
        bundles[time].append(i)
    for ids in bundles.values():
        old, oldmem = list(scratch), list(memory)
        for i in ids:
            op = ops[i]
            args = [old[addresses[r] : addresses[r] + ops[r].width] for r in op.inputs]
            if op.kind == "store":
                memory[op.imm : op.imm + len(args[0])] = args[0]
                continue
            if op.kind == "const":
                out = [op.imm]
            elif op.kind == "load":
                out = oldmem[op.imm : op.imm + op.width]
            elif op.kind == "broadcast":
                out = args[0] * 8
            elif op.kind == "select":
                out = [a if p else b for p, a, b in zip(*args)]
            elif op.kind == "add":
                out = [a + b for a, b in zip(*args)]
            elif op.kind == "sub":
                out = [a - b for a, b in zip(*args)]
            elif op.kind == "fma":
                out = [a * b + c for a, b, c in zip(*args)]
            else:
                raise ValueError(op.kind)
            scratch[addresses[i] : addresses[i] + op.width] = [x & MASK for x in out]


def main():
    for fixture, groups, shared, nested, tail in [
        ("late_coordinate", 3, False, True, 8),
        ("multi_group", 6, False, True, 0),
        ("shared_single_group", 1, True, False, 0),
    ]:
        ops, outputs = build_graph(groups, shared, nested, tail)
        expected = {}
        for mode in ("original", "forced", "open"):
            solver, status, (variants, calendar) = schedule(ops, outputs, groups, mode)
            for seed in (12, 1133, 451):
                rng = random.Random(seed)
                mem = [rng.randrange(2**32) for i in range(300)]
                for g in range(groups):
                    mem[(g + 1) * 16] = 0
                    mem[(g + 1) * 16 + 1] = 2
                replay(ops, calendar, mem)
                assert expected.setdefault(seed, mem) == mem
            stats = solver.response_proto
            print(
                f"{fixture}/{mode} cycles={solver.objective_value:g} bound={solver.best_objective_bound:g} "
                f"det_time={stats.deterministic_time:.9f} status={solver.status_name(status)} "
                f"branches={stats.num_branches} conflicts={stats.num_conflicts} "
                f"binary_prop={stats.num_binary_propagations} integer_prop={stats.num_integer_propagations} "
                f"folded={sum(variants)}/{groups} census={dict(collections.Counter(ops[i].engine for _, i in calendar))}"
            )


if __name__ == "__main__":
    main()
