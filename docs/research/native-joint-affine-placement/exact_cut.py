"""Minimize the producer/gather cut recovered from an independently emitted SSA program."""

from collections import defaultdict
import json
from pathlib import Path
import random
import sys
from ortools.sat.python import cp_model
from solver.count_bounds import affine_gather_sources as affine
import problem
from upstream.tests import frozen_problem


def cut(export):
    index = affine.Index(export)
    p, t, bits, _ = next(affine.families(index))
    parents, earlier = index.leaves(p)
    assert not parents
    inputs = set(bits) | set(earlier)
    loads = tuple(index.gathers[p]) + tuple(index.gathers[t])
    ids = {op["id"]: j for j, op in enumerate(index.ops)}
    stages = {ids[m["source"]] for j in loads for m in index.ops[j].get("mem_deps", ()) if m["kind"] == "raw"}
    assert stages and all(index.ops[j]["opcode"] == "vstore" for j in stages)
    payloads = {affine.register(index.ops[j]["srcs"][1]) for j in stages}
    assert all(v[1] == "vector" for v in payloads)
    needed = set()
    dependencies = defaultdict(set)

    def origin(v):
        if v not in index.defs and v[1] == "scalar" and v[0] in index.owners:
            return index.owners[v[0]]
        return v, 0

    def visit(j):
        if j in needed:
            return
        needed.add(j)
        op = index.ops[j]
        for s in op["srcs"]:
            if "VReg" not in s:
                continue
            v, _ = origin(affine.register(s))
            if v in inputs | payloads or v == (0, "scalar"):
                continue
            source = index.defs[v]
            dependencies[j].add(source)
            visit(source)
        if j in loads:
            dependencies[j].update(ids[m["source"]] for m in op["mem_deps"] if m["kind"] == "raw")

    for j in (*stages, *loads):
        visit(j)
    supported = {
        "vload",
        "vstore",
        "load",
        "const",
        "const_choice",
        "vbroadcast",
        "+",
        "-",
        "*",
        "<<",
        "multiply_add",
        "vselect",
        "add_imm",
        "==",
    }
    assert set(index.ops[j]["opcode"] for j in needed) <= supported
    return index, loads, stages, inputs, payloads, needed, dependencies, origin


def solve(export, budget=1.0):
    index, loads, stages, inputs, payloads, needed, deps, origin = cut(export)
    n = len(needed)
    successors = defaultdict(set)
    for j in needed:
        for parent in deps[j]:
            successors[parent].add(j)
    longest = {}
    for j in sorted(needed, reverse=True):
        longest[j] = 1 + max((longest[k] for k in successors[j]), default=0)
    hint = {}
    for tick in range(n):
        ready = [j for j in needed if j not in hint and all(k in hint for k in deps[j])]
        for eng, cap in problem.SLOT_LIMITS.items():
            group = sorted((j for j in ready if index.ops[j]["engine"] == eng), key=lambda j: (-longest[j], j))
            for j in group[:cap]:
                hint[j] = tick
        if len(hint) == n:
            break
    upper = max(hint.values()) + 1
    model = cp_model.CpModel()
    starts = {}
    earliest = {}
    ends = model.new_int_var(1, upper, "cycles")
    intervals = defaultdict(list)
    at = defaultdict(list)
    equivalent = defaultdict(list)
    for j in sorted(needed):
        earliest[j] = max((earliest[k] + 1 for k in deps[j]), default=0)
        domain = range(earliest[j], upper - longest[j] + 1)
        choices = [model.new_bool_var(f"x{j}_{t}") for t in domain]
        model.add_exactly_one(choices)
        starts[j] = model.new_int_var(domain.start, domain.stop - 1, f"t{j}")
        model.add(starts[j] == sum(t * x for t, x in zip(domain, choices)))
        model.add(ends >= starts[j] + longest[j])
        for parent in deps[j]:
            model.add(starts[j] > starts[parent])
        engine = index.ops[j]["engine"]
        equivalent[engine, frozenset(deps[j]), frozenset(successors[j])].append(j)
        intervals[engine].append(j)
        for t, x in zip(domain, choices):
            at[engine, t].append(x)
            model.add_hint(x, int(hint[j] == t))
    for (engine, _), choices in at.items():
        model.add(sum(choices) <= problem.SLOT_LIMITS[engine])
    for group in equivalent.values():
        for first, second in zip(group, group[1:]):
            model.add(starts[first] <= starts[second])
    model.minimize(ends)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    assert status == cp_model.OPTIMAL, (solver.status_name(status), solver.objective_value, solver.best_objective_bound)
    # Fresh static allocation for SSA values. Real vector lane aliases are preserved.
    regs = {(0, "scalar"): 0}
    pc = 8

    def reg(v):
        nonlocal pc
        owner, lane = origin(v)
        if owner not in regs:
            regs[owner] = pc
            pc += 8 if owner[1] == "vector" else 1
        return regs[owner] + lane

    code = [{} for _ in range(solver.value(ends))]
    for j in sorted(needed):
        op = index.ops[j]
        opcode = op["opcode"]
        slot = ["const" if opcode == "const_choice" else opcode]
        dest = affine.destination(op)
        if dest:
            slot.append(reg(dest))
        slot.extend([reg(affine.register(s)) if "VReg" in s else s["Imm"] for s in op["srcs"]])
        code[solver.value(starts[j])].setdefault(op["engine"], []).append(slot)
    assert pc <= problem.SCRATCH_SIZE
    # Give each staged cell a unique value and compare each gathered word with its expected
    # stage or original memory. Run asynchronously selected group paths on both actual Machines.
    contents = {}
    coverage = defaultdict(set)
    for abi in (problem, frozen_problem):
        for cohort, seed in enumerate((1, 67, 123, 9241)):
            rng = random.Random(seed)
            tree = abi.Tree(6, [rng.randrange(1 << 30) for _ in range(127)])
            inp = abi.Input([0] * 64, [rng.randrange(1 << 30) for _ in range(64)], 7)
            mem = abi.build_mem_image(tree, inp)
            m = abi.Machine(mem, code, abi.DebugInfo({}))
            for serial, v in enumerate(sorted(payloads)):
                m.cores[0].scratch[reg(v) : reg(v) + 8] = [90000 + 8 * serial + k for k in range(8)]
            for bit, v in enumerate(sorted(inputs)):
                m.cores[0].scratch[reg(v) : reg(v) + 8] = [((8 * cohort + lane) >> bit) & 1 for lane in range(8)]
            m.run()
            assert m.mem[: mem[5]] == mem[: mem[5]] and m.mem[mem[6] + 64 :] == mem[mem[6] + 64 :]
            observed = []
            for j in loads:
                op = index.ops[j]
                address = m.cores[0].scratch[reg(affine.register(op["srcs"][0]))]
                coverage[abi.__name__, op["region"]["depth"]].add(address)
                out = reg(affine.destination(op))
                assert m.cores[0].scratch[out : out + 3] == m.mem[address : address + 3]
                assert all(90000 <= x < 90000 + 8 * len(payloads) for x in m.mem[address : address + 3])
                observed.extend(m.mem[address : address + 3])
            contents[abi.__name__, seed] = observed
    assert all(len(addresses) == 1 << depth for (_, depth), addresses in coverage.items())
    return dict(
        verified_rows={str(k): len(v) for k, v in coverage.items()},
        operations=len(needed),
        stages=len(stages),
        gathers=len(loads),
        issues={e: len(v) for e, v in intervals.items()},
        cycles=solver.value(ends),
        bound=solver.best_objective_bound,
        dt=solver.response_proto.deterministic_time,
    ), contents


if __name__ == "__main__":
    rows = {}
    control = None
    for arg in sys.argv[1:]:
        row, results = solve(json.loads(Path(arg).read_text()))
        if control is None:
            control = results
        else:
            assert results == control
        rows[Path(arg).name] = row
    print(json.dumps(rows, indent=2))
