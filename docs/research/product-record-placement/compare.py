"""Compile constant record lookups from independent flags or a packed prefix."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import random

import ortools
from ortools.sat.python import cp_model
import problem
from scripts.inspect_schedule import slot_effects
from scripts.research.fixed_issue_bounds import issue_windows
from scripts.research.product_record_layout import measure, search
from solver.count_bounds.record_region import RecordRegion, place_relative_records
from upstream.tests import frozen_problem

V = 8
CAP = {k: frozen_problem.SLOT_LIMITS[k] for k in ("load", "valu", "alu", "flow")}
MASK = 2**32 - 1


@dataclass
class Op:
    engine: str
    slot: tuple
    parents: set


class Program:
    def __init__(self, warm):
        self.ops = []
        self.defs = {}
        self.constants = {}
        self.input_words = 104 if warm else 40
        self.next_word = self.input_words
        self.outputs = []

    def reserve(self, words):
        start = self.next_word
        self.next_word += words
        if self.next_word > problem.SCRATCH_SIZE:
            raise ValueError("scratch overflow")
        return start

    def emit(self, engine, slot):
        writes, reads = slot_effects(engine, slot)
        parents = set()
        for base, width in reads:
            for addr in range(base, base + width):
                if addr in self.defs:
                    parents.add(self.defs[addr])
                elif addr >= self.input_words:
                    raise ValueError("uninitialized operand")
        for base, width in writes:
            for addr in range(base, base + width):
                if addr < self.input_words or addr in self.defs:
                    raise ValueError("expected an SSA destination")
                self.defs[addr] = len(self.ops)
        self.ops.append(Op(engine, slot, parents))
        return slot[1]

    def vector(self, opcode, *sources):
        engine = "flow" if opcode == "vselect" else "valu"
        return self.emit(engine, (opcode, self.reserve(V), *sources))

    def const(self, value):
        value &= MASK
        if value not in self.constants:
            scalar = self.emit("load", ("const", self.reserve(1), value))
            self.constants[value] = self.vector("vbroadcast", scalar)
        return self.constants[value]

    def records(self, ptr, words):
        records = [self.emit("load", ("vload", self.reserve(V), ptr + lane)) for lane in range(V)]
        self.outputs.append((records, words))
        return records


def compile_program(layout, mode, *, hoist=False):
    packed = mode == "packed"
    cursor = mode in ("cursor", "warm")
    p = Program(mode == "warm")
    v, c = p.vector, p.const
    if cursor:
        parent = 0
        a = v("&", 3 * V, c(1))
        if layout is None and not hoist:
            index = v("*", parent, c(pow(3, -1, 2**32)))
    elif layout is None or isinstance(layout, RecordRegion):
        if packed:
            index = v(">>", 0, c(1))
            if layout is not None:
                a = v("&", 0, c(1))
        else:
            h, m, l, a = [v("&", j * V, c(1)) for j in range(4)]
            prefix = v("multiply_add", h, c(2), m)
            index = v("multiply_add", prefix, c(2), l)
        # The canonical table contains eight parent triples followed by 32 child quads.
        parent = (
            v("multiply_add", index, c(layout.stride), c(layout.origin)) if layout is not None else v("*", index, c(3))
        )
    else:
        if packed:
            h = v(">>", 0, c(3))
            m = v("&", v(">>", 0, c(2)), c(1))
            raw_l = v(">>", 0, c(1))
            a = v("&", 0, c(1))
        else:
            h, m, a = [v("&", j * V, c(1)) for j in (0, 1, 3)]
            raw_l = 2 * V
        addend = v("vselect", h, c(layout.origin + layout.first_addend_difference), c(layout.origin))
        factor = v("vselect", m, c(-layout.first_factors[1]), c(-layout.first_factors[0]))
        parent = v("multiply_add", factor, v("|", raw_l, c(-2)), addend)

    if mode == "warm":
        parents = [40 + V * lane for lane in range(V)]
        p.outputs.append((parents, 3))
    else:
        parents = p.records(parent, 3)
    # The next decision uses a field from each actually selected parent.
    signal = p.reserve(V)
    for lane, address in enumerate(parents):
        p.emit("alu", ("^", signal + lane, address, 4 * V + lane))

    if layout is None:
        if hoist:
            if cursor:
                base = v("multiply_add", parent, c(16 * pow(3, -1, 2**32)), c(24))
                base = v("multiply_add", a, c(8), base)
            elif packed:
                base = v("multiply_add", 0, c(8), c(24))
            else:
                base = v("multiply_add", index, c(16), c(24))
                base = v("multiply_add", a, c(8), base)
            child = v("multiply_add", v("&", signal, c(1)), c(4), base)
        elif packed:
            child_index = v("multiply_add", 0, c(2), v("&", signal, c(1)))
        else:
            subindex = v("multiply_add", a, c(2), v("&", signal, c(1)))
            child_index = v("multiply_add", index, c(4), subindex)
        if not hoist:
            child = v("multiply_add", child_index, c(4), c(24))
    else:
        steps = layout.steps if isinstance(layout, RecordRegion) else tuple(-s for s in layout.second_factors)
        factor = v("vselect", a, c(steps[1]), c(steps[0]))
        child = v("multiply_add", factor, v("|", signal, c(-2)), parent)
    p.records(child, 4)
    return p


def solve(programs, budget, *, capacities=CAP, bounds="windows"):
    if bounds not in {"windows", "none", "counts", "floor"}:
        raise ValueError("unknown issue-bound formulation")
    model = cp_model.CpModel()
    horizon = min(len(p.ops) for p in programs.values())
    end = model.new_int_var(0, horizon, "cycles")
    choose, starts = {}, {}
    intervals = defaultdict(list)
    graphs = {}
    floors = []
    for label, p in programs.items():
        choose[label] = take = model.new_bool_var(label)
        starts[label] = ss = [model.new_int_var(0, horizon - 1, f"{label}{i}") for i in range(len(p.ops))]
        heads, tails, floor = issue_windows(
            [{j: 1 for j in op.parents} for op in p.ops], [op.engine for op in p.ops], capacities
        )
        graphs[label] = digest(
            {
                "capacities": capacities,
                "ops": [(op.engine, op.slot, sorted(op.parents)) for op in p.ops],
                "heads": heads,
                "tails": tails,
                "floor": floor,
            }
        )
        if bounds != "windows":
            heads, tails = [0] * len(p.ops), [0] * len(p.ops)
            if bounds == "none":
                floor = 1
            elif bounds == "counts":
                counts = Counter(op.engine for op in p.ops)
                floor = max((count + capacities[e] - 1) // capacities[e] for e, count in counts.items())
        floors.append(floor)
        model.add(end >= floor).only_enforce_if(take)
        for i, op in enumerate(p.ops):
            model.add(ss[i] >= heads[i]).only_enforce_if(take)
            interval = model.new_optional_fixed_size_interval_var(ss[i], 1, take, f"{label}-use{i}")
            intervals[op.engine].append(interval)
            model.add(end >= ss[i] + tails[i] + 1).only_enforce_if(take)
            for j in op.parents:
                model.add(ss[i] > ss[j]).only_enforce_if(take)
    model.add_exactly_one(choose.values())
    if bounds in ("counts", "floor"):
        model.add(end >= min(floors))
    for engine, tasks in intervals.items():
        model.add_cumulative(tasks, [1] * len(tasks), capacities[engine])
    model.minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    result = solver.solve(model)
    if result not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(solver.status_name(result))
    name = next(k for k in choose if solver.value(choose[k]))
    tape = [{} for _ in range(solver.value(end))]
    ticks = [solver.value(x) for x in starts[name]]
    for i, op in enumerate(programs[name].ops):
        if any(ticks[i] <= ticks[j] for j in op.parents):
            raise ValueError("broken SSA dependence")
        slots = tape[ticks[i]].setdefault(op.engine, [])
        slots.append(op.slot)
        if len(slots) > capacities[op.engine]:
            raise ValueError("overfull issue cycle")
    return (
        name,
        tape,
        dict(
            cycles=len(tape),
            bound=solver.best_objective_bound,
            status=solver.status_name(result),
            deterministic=solver.response_proto.deterministic_time,
            graph_sha256=graphs,
            tape_sha256=digest(tape),
            variables=len(model.proto.variables),
            constraints=len(model.proto.constraints),
        ),
    )


def replay(p, tape, layout, mode, seed):
    rng = random.Random(seed)
    memory = [rng.getrandbits(32) for _ in range(256)]
    parent_data = [[rng.getrandbits(32) for _ in range(3)] for _ in range(8)]
    child_data = [[rng.getrandbits(32) for _ in range(4)] for _ in range(32)]
    if isinstance(layout, RecordRegion):
        parent_starts, child_starts = {}, {}
        for i in range(len(parent_data)):
            key = i >> 2, i >> 1 & 1, 1 - (i & 1)
            parent_starts[key] = layout.parent(i)
            for a in range(2):
                for b in range(2):
                    child_starts[key + (a, 1 - b)] = layout.child(i, a, b)
    else:
        parent_starts, child_starts = layout.rows() if layout is not None else ({}, {})
    for i, record in enumerate(parent_data):
        dest = parent_starts[i >> 2, i >> 1 & 1, 1 - (i & 1)] if layout is not None else 3 * i
        memory[dest : dest + 3] = record
    for j, record in enumerate(child_data):
        dest = (
            child_starts[j >> 4, j >> 3 & 1, 1 - (j >> 2 & 1), j >> 1 & 1, 1 - (j & 1)]
            if layout is not None
            else 24 + 4 * j
        )
        memory[dest : dest + 4] = record
    signals = [[rng.getrandbits(32) for _ in range(V)] for _ in range(5)]
    prefixes = [sum((signals[b][lane] & 1) << (3 - b) for b in range(4)) for lane in range(V)]
    if mode in ("cursor", "warm"):
        signals[0] = [
            parent_starts[j >> 3, j >> 2 & 1, 1 - (j >> 1 & 1)] if layout is not None else 3 * (j >> 1)
            for j in prefixes
        ]
    elif mode == "packed":
        signals[0] = prefixes
    for abi in (problem, frozen_problem):
        machine = abi.Machine(memory[:], tape, abi.DebugInfo(scratch_map={}), n_cores=1)
        scratch = machine.cores[0].scratch
        for j, signal in enumerate(signals):
            scratch[V * j : V * (j + 1)] = signal
        if mode == "warm":
            for lane in range(V):
                source = signals[0][lane]
                start = 40 + lane * V
                scratch[start : start + V] = memory[source : source + V]
        machine.run()
        if machine.cycle != len(tape) or machine.mem != memory:
            raise ValueError("incorrect elapsed cycles or ROM changed")
        for lane, prefix in enumerate(prefixes):
            parent = parent_data[prefix >> 1]
            low = (signals[4][lane] ^ parent[0]) & 1
            child = child_data[2 * prefix + low]
            for (records, width), want in zip(p.outputs, (parent, child), strict=True):
                addr = records[lane]
                if scratch[addr : addr + width] != want:
                    raise ValueError("wrong selected record")


def digest(payload):
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--input", choices=("flags", "packed", "cursor", "warm"), default="flags")
    parser.add_argument("--linear-parent", action="store_true", help="use the normal compiler's signed child bands")
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("expected a positive finite deterministic budget")
    layouts = [] if args.linear_parent else search(200, alignment=4)

    def order(layout):
        stats = measure(layout, 3, 4)
        return stats["mixed_packs"], stats["occupied_packs"], stats["read_span"]

    layout = place_relative_records(8, 3, 4, 256) if args.linear_parent else min(layouts, key=order)
    options = {"dense": None, "dense-hoisted": None, "product": layout}
    arms = {name: compile_program(shape, args.input, hoist=name == "dense-hoisted") for name, shape in options.items()}
    original = {k: v for k, v in arms.items() if options[k] is None}
    seeds = (0, 123, 9241)
    for label, choices in [("original", original), ("forced", {"product": arms["product"]}), ("open", arms)]:
        name, tape, proof = solve(choices, args.budget)
        for seed in seeds:
            replay(arms[name], tape, options[name], args.input, seed)
        row = dict(
            arm=label,
            chosen=name,
            input=args.input,
            budget=args.budget,
            ortools=ortools.__version__,
            workers=1,
            solver_seed=0,
            replay_seeds=seeds,
            abis=["local", "frozen"],
            scratch_extent=arms[name].next_word,
            issues=Counter(op.engine for op in arms[name].ops),
            **proof,
        )
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
