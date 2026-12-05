"""Compile, reschedule, and replay a record selector with shared control and live bank backing."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import argparse
import json
import math
import random
from hashlib import sha256

import problem as local
from exact import schedules
from hints import port_hints

from ortools.sat.python import cp_model

from scripts.inspect_schedule import slot_effects
from scripts.research.predicate_store_routing import route_tables
from upstream.tests import frozen_problem as isa

V = 8
CAP = {e: isa.SLOT_LIMITS[e] for e in ("alu", "valu", "load", "store", "flow")}
TABLES = (("left", "left", "right", "right"), ("p00", "p01", "p10", "p11"))
FIELDS = ("left", "right", "p00", "p01", "p10", "p11")
MASK = 0xFFFFFFFF


@dataclass
class Op:
    engine: str
    slot: list
    pred: dict


class Program:
    def __init__(self):
        self.ops = []
        self.next = 1
        self.scratch_writes = {}
        self.scratch_reads = defaultdict(set)
        self.mem_reads = defaultdict(set)
        self.mem_writes = defaultdict(set)

    def reg(self, n=1):
        base = self.next
        self.next += n
        if self.next > 1535:
            raise ValueError("scratch budget")
        return base

    def emit(self, engine, slot, *, reads=(), writes=(), definite=False):
        idx = len(self.ops)
        edges = {}

        def depend(j, lag):
            edges[j] = max(edges.get(j, 0), lag)

        w, r = slot_effects(engine, slot)
        src = {x for start, width in r for x in range(start, start + width)}
        dest = {x for start, width in w for x in range(start, start + width)}
        for a in src:
            if a in self.scratch_writes:
                depend(self.scratch_writes[a], 1)
            elif a != 0:
                raise ValueError(f"uninitialized scratch word {a}")
        for a in dest:
            if a in self.scratch_writes:
                depend(self.scratch_writes[a], 1)
            for j in self.scratch_reads[a]:
                depend(j, 0)
            self.scratch_writes[a] = idx
            self.scratch_reads[a].clear()
        for a in src - dest:
            self.scratch_reads[a].add(idx)
        for a in reads:
            for j in self.mem_writes[a]:
                depend(j, 1)
            self.mem_reads[a].add(idx)
        for a in writes:
            for j in self.mem_reads[a]:
                depend(j, 0)
            for j in self.mem_writes[a]:
                depend(j, 1)
            if definite:
                self.mem_reads[a].clear()
                self.mem_writes[a].clear()
            self.mem_writes[a].add(idx)
        self.ops.append(Op(engine, slot, edges))

    def const(self, k):
        r = self.reg()
        self.emit("load", ["const", r, k])
        return r

    def vec(self, engine, op, *args):
        r = self.reg(V)
        self.emit(engine, [op, r, *args])
        return r

    def loadvec(self, address, ptr=None):
        if ptr is None:
            ptr = self.const(address)
        r = self.reg(V)
        self.emit("load", ["vload", r, ptr], reads=range(address, address + V))
        return r

    def constant_vector(self, value):
        return self.vec("valu", "vbroadcast", self.const(value))


def compile_arm(arm, *, mixing=0, late=True):
    """The memory interface consists of input records, flags, outputs and two live backing arrays."""
    p = Program()
    packets = [p.loadvec(8 * i) for i in range(V)]
    hi = p.loadvec(64)
    signal = p.loadvec(72)
    field = {name: [r + k for r in packets] for k, name in enumerate(FIELDS)}

    def low(child):
        if late:
            combined = p.vec("valu", "^", signal, child)
            return p.vec("valu", "&", combined, p.constant_vector(1))
        return signal

    def transpose(name):
        vec = p.reg(V)
        for j, r in enumerate(field[name]):
            p.emit("alu", ["+", vec + j, r, 0])
        return vec

    if arm == "scalar":

        def mux(flag, yes, no):
            out = p.reg(V)
            for j in range(V):
                p.emit("flow", ["select", out + j, flag + j, yes[j], no[j]])
            return out

        child = mux(hi, field["right"], field["left"])
        lo = low(child)
        one = mux(hi, field["p11"], field["p01"])
        zero = mux(hi, field["p10"], field["p00"])
        pointer = mux(lo, range(one, one + V), range(zero, zero + V))
    elif arm == "transpose":
        cols = {k: transpose(k) for k in FIELDS}
        child = p.vec("flow", "vselect", hi, cols["right"], cols["left"])
        lo = low(child)
        one = p.vec("flow", "vselect", hi, cols["p11"], cols["p01"])
        zero = p.vec("flow", "vselect", hi, cols["p10"], cols["p00"])
        pointer = p.vec("flow", "vselect", lo, one, zero)
    elif arm == "stores":
        plan = route_tables(TABLES, [1, 2])
        bank, trash = 96, 104
        homes = {}
        for mask, base in ((15, bank), (0, trash)):
            homes[mask] = p.reg(V)
            for j in range(V):
                p.emit("load", ["const", homes[mask] + j, base + j])
        spare = [p.loadvec(base, homes[mask]) for mask, base in ((15, bank), (0, trash))]
        predicates = [hi]
        for stage, writes in enumerate(plan.writes):
            for op in plan.selects:
                if op.mask not in homes and op.predicate < len(predicates) and op.yes in homes and op.no in homes:
                    homes[op.mask] = p.vec("flow", "vselect", predicates[op.predicate], homes[op.yes], homes[op.no])
            for write in writes:
                for j, v in enumerate(field[write.field]):
                    locations = [bank + j] if write.mask == 15 else [bank + j, trash + j]
                    p.emit("store", ["store", homes[write.mask] + j, v], writes=locations, definite=write.mask == 15)
            out = p.loadvec(bank, homes[15])
            if stage == 0:
                child = out
                predicates.append(low(child))
            else:
                pointer = out
        for mask, base, vec in zip((15, 0), (bank, trash), spare, strict=True):
            p.emit("store", ["vstore", homes[mask], vec], writes=range(base, base + V), definite=True)
    else:
        raise ValueError(arm)
    # A record-local checksum of its eight independent samples is also returned.
    # The scalar lowering has one dependence chain per record. Its implementation
    # stays fixed across all three arms.
    if mixing:
        mixed = p.reg(V)
        for j, record in enumerate(packets):
            sums = []
            for stream in range(3):
                state = record + (stream + 5) % 8
                for step in range(mixing):
                    target = p.reg()
                    p.emit(
                        "alu",
                        [
                            ("^", "+", "*")[(step + stream) % 3],
                            target,
                            state,
                            record + ((step * (1 + 2 * stream) + stream) % 8),
                        ],
                    )
                    state = target
                sums.append(state)
            combined = p.reg()
            p.emit("flow", ["select", combined, hi + j, sums[0], sums[1]])
            p.emit("alu", ["^", mixed + j, combined, sums[2]])
        pointer = p.vec("valu", "^", pointer, mixed)
    for base, r in ((80, child), (88, pointer)):
        p.emit("store", ["vstore", p.const(base), r], writes=range(base, base + V), definite=True)
    return p


def greedy(program, *, tails=None):
    succ = [[] for _ in program.ops]
    for i, o in enumerate(program.ops):
        for j, lag in o.pred.items():
            succ[j].append((i, lag))
    height = [1] * len(succ)
    for j in reversed(range(len(succ))):
        height[j] = max((height[k] + lag for k, lag in succ[j]), default=1)
    if tails is not None:
        height = [x + 1 for x in tails]
    done = {}
    t = 0
    while len(done) < len(succ):
        capacity = dict(CAP)
        while True:
            candidates = [
                i
                for i, o in enumerate(program.ops)
                if i not in done
                and capacity[o.engine]
                and all(j in done and done[j] + lag <= t for j, lag in o.pred.items())
            ]
            if not candidates:
                break
            i = max(candidates, key=lambda i: (height[i], -i))
            capacity[program.ops[i].engine] -= 1
            done[i] = t
        t += 1
    return [done[i] for i in range(len(succ))]


def release_bounds(nodes, engines):
    """Prove earliest releases using each ancestor's mandatory issue and path lag."""
    ancestors = []
    release = []
    for i, (pred, eng) in enumerate(zip(nodes, engines, strict=True)):
        lag = {i: 0}
        bound = 0
        for j, edge in pred.items():
            bound = max(bound, release[j] + edge)
            for k, dist in ancestors[j].items():
                lag[k] = max(lag.get(k, 0), dist + edge)
        ancestors.append(lag)
        jobs = defaultdict(list)
        for j, offset in lag.items():
            if engines[j] in CAP:
                jobs[engines[j]].append((release[j] if j < i else bound, offset))
        for e, tasks in jobs.items():
            for b in set(offset for _, offset in tasks):
                starts = sorted((r for r, lag in tasks if lag >= b), reverse=True)
                for n, start in enumerate(starts, 1):
                    # n jobs must issue in inclusive [start, date(i)-b].
                    bound = max(bound, start + b - 1 + (n + CAP[e] - 1) // CAP[e])
        release.append(bound)
    return release


def windows(p):
    n = len(p.ops)
    edges = [o.pred for o in p.ops] + [{i: 1 for i in range(n)}]
    engines = [o.engine for o in p.ops] + [None]
    lo = release_bounds(edges, engines)
    reverse = [{} for _ in range(n)]
    for i, o in enumerate(p.ops):
        for j, lag in o.pred.items():
            reverse[n - j - 1][n - i - 1] = lag
    tails = release_bounds(reverse, list(reversed(engines[:-1])))[::-1]
    return lo[:-1], tails, lo[-1]


def solve_intervals(programs, budget, hints, bounds, decision=None):
    chosen = min(hints, key=lambda arm: max(hints[arm]))
    horizon = 1 + max(hints[chosen]) if decision is None else decision
    use_hint = max(hints[chosen]) < horizon
    m = cp_model.CpModel()
    objective = m.new_int_var(1, horizon, "cycles")
    flags = {arm: m.new_bool_var(arm) for arm in programs}
    m.add_exactly_one(flags.values())
    allstarts = {}
    for label, p in programs.items():
        on = flags[label]
        starts = []
        resources = defaultdict(list)
        lower, tails, floor = bounds[label]
        m.add(objective >= floor).only_enforce_if(on)
        if use_hint:
            m.add_hint(on, int(label == chosen))
        for i, o in enumerate(p.ops):
            t = m.new_int_var(0, horizon - 1, f"{label}_{i}")
            m.add(t >= lower[i]).only_enforce_if(on)
            m.add(t + tails[i] + 1 <= objective).only_enforce_if(on)
            for j, lag in o.pred.items():
                m.add(t >= starts[j] + lag).only_enforce_if(on)
            resources[o.engine].append(m.new_optional_fixed_size_interval_var(t, 1, on, f"i_{label}_{i}"))
            if use_hint:
                m.add_hint(t, hints[label][i] if label == chosen else 0)
            starts.append(t)
        for e, ws in resources.items():
            m.add_cumulative(ws, [1] * len(ws), CAP[e])
            m.add(objective >= (len(ws) + CAP[e] - 1) // CAP[e]).only_enforce_if(on)
        allstarts[label] = starts
    if decision is None:
        m.minimize(objective)
    else:
        m.add(objective == horizon)
    if use_hint:
        m.add_hint(objective, horizon)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(m)
    if status == cp_model.MODEL_INVALID or (decision is None and status == cp_model.INFEASIBLE):
        raise ValueError("interval model rejected its checked feasible schedule")
    if decision is not None:
        return (
            None,
            None,
            dict(status=solver.status_name(status), deterministic=solver.response_proto.deterministic_time),
        )
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return (
            chosen,
            hints[chosen],
            dict(
                status=solver.status_name(status),
                bound=solver.best_objective_bound,
                deterministic=solver.response_proto.deterministic_time,
            ),
        )
    label = next(k for k, b in flags.items() if solver.value(b))
    ticks = [solver.value(t) for t in allstarts[label]]
    return (
        label,
        ticks,
        dict(
            status=solver.status_name(status),
            bound=solver.best_objective_bound,
            deterministic=solver.response_proto.deterministic_time,
        ),
    )


def check(tape, mixing, late, seed):
    rng = random.Random(seed)
    mem = [rng.getrandbits(32) for _ in range(112)]
    mem[64:72] = [rng.randrange(2) for _ in range(V)]
    if not late:
        mem[72:80] = [rng.randrange(2) for _ in range(V)]
    wanted = mem[:]
    for i in range(V):
        row = mem[8 * i : 8 * i + 8]
        h = mem[64 + i]
        child = row[h]
        l = ((mem[72 + i] ^ child) & 1) if late else mem[72 + i]
        mixed = 0
        if mixing:
            sums = []
            for stream in range(3):
                x = row[(stream + 5) % 8]
                for step in range(mixing):
                    y = row[(step * (1 + 2 * stream) + stream) % 8]
                    opcode = (step + stream) % 3
                    x = (x ^ y if opcode == 0 else x + y if opcode == 1 else x * y) & MASK
                sums.append(x)
            mixed = (sums[0] if h else sums[1]) ^ sums[2]
        wanted[80 + i] = child
        wanted[88 + i] = row[2 + 2 * h + l] ^ mixed
    for machine_isa in (local, isa):
        machine = machine_isa.Machine(mem[:], tape, machine_isa.DebugInfo(scratch_map={}), n_cores=1)
        machine.enable_debug = False
        machine.enable_pause = False
        machine.run()
        if machine.mem != wanted or machine.cycle != len(tape):
            raise ValueError("incorrect physical output or cycles")


def graph_digest(program, bounds):
    """Identify the common scheduling inputs independently of the CP encoding and horizon."""
    payload = {
        "capacities": CAP,
        "windows": bounds,
        "ops": [(op.engine, op.slot, sorted(op.pred.items())) for op in program.ops],
    }
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mixing", type=int, default=0)
    parser.add_argument("--budget", type=float, default=16)
    parser.add_argument("--encoding", choices=("interval", "time-index"), default="time-index")
    parser.add_argument("--early-low", action="store_true")
    parser.add_argument(
        "--interval-decision", type=int, default=None, help="Probe a fixed horizon for the forced stores arm"
    )
    args = parser.parse_args()
    late = not args.early_low
    if args.mixing < 0 or not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("positive budget and nonnegative mixing required")
    arms = {a: compile_arm(a, mixing=args.mixing, late=late) for a in ("scalar", "transpose", "stores")}
    bounds = {name: windows(prog) for name, prog in arms.items()}
    hints = {name: port_hints(prog, CAP, greedy(prog), *bounds[name][:2]) for name, prog in arms.items()}
    graphs = {name: graph_digest(prog, bounds[name]) for name, prog in arms.items()}
    if args.interval_decision is not None:
        if args.interval_decision < 1:
            parser.error("expected a positive decision horizon")
        arm = "stores"
        _, _, proof = solve_intervals(
            {arm: arms[arm]}, args.budget, {arm: hints[arm]}, {arm: bounds[arm]}, args.interval_decision
        )
        print(
            json.dumps(
                dict(
                    arm=arm,
                    horizon=args.interval_decision,
                    encoding="interval-decision",
                    budget=args.budget,
                    mixing=args.mixing,
                    late=late,
                    graph_sha256={arm: graphs[arm]},
                    **proof,
                )
            )
        )
        return
    for label, subset in [(a, {a: p}) for a, p in arms.items()] + [
        ("original", {k: arms[k] for k in ("scalar", "transpose")}),
        ("open", arms),
    ]:
        domains = {k: bounds[k] for k in subset}
        warm = {k: hints[k] for k in subset}
        if args.encoding == "time-index":
            name, ticks, proof = schedules(subset, CAP, warm, domains, args.budget)
        else:
            name, ticks, proof = solve_intervals(subset, args.budget, warm, domains)
        selected = subset[name]
        tape = [{} for _ in range(max(ticks) + 1)]
        for i, (op, t) in enumerate(zip(selected.ops, ticks, strict=True)):
            if any(ticks[j] + lag > t for j, lag in op.pred.items()):
                raise ValueError("dependency violation")
            slots = tape[t].setdefault(op.engine, [])
            slots.append(op.slot)
            if len(slots) > CAP[op.engine]:
                raise ValueError("engine overflow")
        seeds = (67, 123, 9241)
        for seed in seeds:
            check(tape, args.mixing, late, seed)
        digest = sha256(json.dumps(tape, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        row = dict(
            arm=label,
            mixing=args.mixing,
            late=late,
            budget=args.budget,
            encoding=args.encoding,
            chosen=name,
            graph_sha256={arm: graphs[arm] for arm in subset},
            cycles=len(tape),
            scratch_extent=selected.next,
            issues=dict(Counter(o.engine for o in selected.ops)),
            seeds=seeds,
            tape_sha256=digest,
            **proof,
        )
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
