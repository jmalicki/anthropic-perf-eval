"""Price a stored continuation against affine address formation in matched SSA cuts."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import product
import json
from pathlib import Path
import random
import runpy

import problem
from ortools.sat.python import cp_model
from upstream.tests import frozen_problem
from scripts.research.fixed_issue_bounds import issue_windows

helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "product-record-placement" / "compare.py"))
Program = helpers["Program"]
V = 8
HOME = 2304
SINK = HOME + 16
WIDE_LANES = (0, 4)


def schedule(programs, budget):
    capacity = problem.SLOT_LIMITS
    hints = {}
    for name, program in programs.items():
        busy = Counter()
        times = []
        for op in program.ops:
            tick = max((times[i] + 1 for i in op.parents), default=0)
            while busy[tick, op.engine] == capacity[op.engine]:
                tick += 1
            times.append(tick)
            busy[tick, op.engine] += 1
        hints[name] = times
    incumbent = min(hints, key=lambda label: max(hints[label]))
    horizon = max(hints[incumbent]) + 1
    model = cp_model.CpModel()
    end = model.new_int_var(1, horizon, "end")
    choices, times, tasks = {}, {}, defaultdict(list)
    for label, program in programs.items():
        active = choices[label] = model.new_bool_var(label)
        model.add_hint(active, label == incumbent)
        chosen_times = times[label] = [
            model.new_int_var(0, horizon - 1, f"{label}{i}") for i in range(len(program.ops))
        ]
        heads, tails, window_floor = issue_windows(
            [{j: 1 for j in op.parents} for op in program.ops],
            [op.engine for op in program.ops],
            capacity,
        )
        counts = Counter(op.engine for op in program.ops)
        port_floor = max((n + capacity[engine] - 1) // capacity[engine] for engine, n in counts.items())
        model.add(end >= max(window_floor, port_floor)).only_enforce_if(active)
        for i, op in enumerate(program.ops):
            tick = chosen_times[i]
            model.add(tick >= heads[i]).only_enforce_if(active)
            model.add_hint(tick, hints[label][i] if label == incumbent else 0)
            tasks[op.engine].append(model.new_optional_fixed_size_interval_var(tick, 1, active, f"{label}:{i}"))
            model.add(end >= tick + tails[i] + 1).only_enforce_if(active)
            for j in op.parents:
                model.add(tick > chosen_times[j]).only_enforce_if(active)
    model.add_exactly_one(choices.values())
    model.add_hint(end, horizon)
    for engine, intervals in tasks.items():
        model.add_cumulative(intervals, [1] * len(intervals), capacity[engine])
    model.minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(solver.status_name(status))
    name = next(n for n, v in choices.items() if solver.value(v))
    ticks = [solver.value(x) for x in times[name]]
    tape = [{} for _ in range(solver.value(end))]
    for i, op in enumerate(programs[name].ops):
        assert all(ticks[j] < ticks[i] for j in op.parents)
        slots = tape[ticks[i]].setdefault(op.engine, [])
        slots.append(op.slot)
        assert len(slots) <= capacity[op.engine]
    return (
        name,
        tape,
        dict(
            cycles=len(tape),
            bound=solver.best_objective_bound,
            status=solver.status_name(status),
            deterministic=solver.response_proto.deterministic_time,
        ),
    )


@dataclass(frozen=True)
class Continuation:
    source: int
    output: int
    count: int
    source_pitch: int
    target_pitch: int

    def pointer(self, ordinal, high, low):
        return self.output + self.target_pitch * (4 * ordinal + 2 * high + low)

    def discover(self, recorded, bounds):
        """Check all reachable branches and the whole load window before opening the arm."""
        if self.source_pitch < 7 or self.count <= 0:
            return False
        row_footprints, live_fields = set(), set()
        for ordinal in range(self.count):
            row = self.source + ordinal * self.source_pitch
            touched = set(range(row, row + V))
            own = set(range(row, row + 7))
            if min(touched) < bounds[0] or max(touched) >= bounds[1] or own & live_fields:
                return False
            live_fields.update(own)
            row_footprints.update(touched)
            for high, low in product((0, 1), repeat=2):
                target = self.pointer(ordinal, high, low)
                key = row + 3 + 2 * high + low
                if recorded.get(key) != target or not bounds[0] <= target <= bounds[1] - V:
                    return False
        target_reads = set(range(self.output, self.pointer(self.count - 1, 1, 1) + V))
        return not row_footprints & target_reads


class Slice(Program):
    def scalar(self, engine, opcode, *sources):
        return self.emit(engine, (opcode, self.reserve(1), *sources))

    def store(self, addr, word, prior, *, wide=False):
        self.emit("store", ("vstore" if wide else "store", addr, word))
        self.ops[-1].parents.update(prior)
        return len(self.ops) - 1


def compile_arm(case, mode, *, paid):
    p = Slice(warm=False)
    p.input_words = p.next_word = 8 * V
    v, c = p.vector, p.const
    source = 0
    high_state, low_state, home, sink = V, 2 * V, 3 * V, 4 * V
    wide = mode == "wide-bank"
    if wide:
        home = 5 * V + 3
    if paid and mode in ("bank", "wide-bank"):
        reach = 3 if wide else 0
        origins = p.reserve(V + reach)
        home, sink = origins + reach, p.reserve(V)
        for i in range(V + reach):
            p.emit("load", ("const", origins + i, HOME - reach + i))
        for lane in range(V):
            p.emit("load", ("const", sink + lane, SINK + lane))
    records = p.records(source, 3)
    # Both predicates depend on the actual packet payload, including the first
    # conditional child. These stand in for the retained hash tails.
    high_signal = p.reserve(V)
    for lane, row in enumerate(records):
        p.emit("alu", ("^", high_signal + lane, high_state + lane, row))
    high = v("&", high_signal, c(1))
    child = p.reserve(V)
    low_signal = p.reserve(V)
    for lane, row in enumerate(records):
        p.emit("flow", ("select", child + lane, high + lane, row + 2, row + 1))
        p.emit("alu", ("^", low_signal + lane, low_state + lane, child + lane))
    low = v("&", low_signal, c(1))
    address_begin = len(p.ops)
    if mode == "arithmetic":
        scale = (4 * case.target_pitch) // case.source_pitch
        assert scale * case.source_pitch == 4 * case.target_pitch
        bias = (case.output - scale * case.source) & 0xFFFFFFFF
        selected = v("vselect", high, c(bias + 2 * case.target_pitch), c(bias))
        high_cursor = v("multiply_add", source, c(scale), selected)
        address = v("multiply_add", low, c(case.target_pitch), high_cursor)
    elif mode == "scalar-select":
        address = p.reserve(V)
        for lane, row in enumerate(records):
            first = p.scalar("flow", "select", low + lane, row + 4, row + 3)
            second = p.scalar("flow", "select", low + lane, row + 6, row + 5)
            p.emit("flow", ("select", address + lane, high + lane, second, first))
    elif mode in ("bank", "wide-bank"):
        wide_prior = set()
        if wide:
            # These contiguous views overlap by seven words; each lane has the
            # four destinations that align its chosen word from the same row.
            wide_low = v("vselect", low, home - 1, home)
            wide_high = v("vselect", low, home - 3, home - 2)
            wide_dest = v("vselect", high, wide_high, wide_low)
            for lane in WIDE_LANES:
                wide_prior = {p.store(wide_dest + lane, records[lane] + 3, wide_prior, wide=True)}
        low_dest = v("vselect", low, home, sink)
        high_dest = v("vselect", high, home, sink)
        both_dest = v("vselect", high, low_dest, sink)
        last = []
        for lane, row in enumerate(records):
            if wide and lane in WIDE_LANES:
                continue
            prior = wide_prior
            for field, dst in enumerate((home, low_dest, high_dest, both_dest), 3):
                prior = {p.store(dst + lane, row + field, prior)}
            last.extend(prior)
        address = p.reserve(V)
        p.emit("load", ("vload", address, home))
        p.ops[-1].parents.update(last)
    else:
        raise ValueError(mode)
    address_issues = dict(Counter(op.engine for op in p.ops[address_begin:]))
    p.records(address, 3)
    return p, address, address_issues


def make_image(case, seed, header):
    rng = random.Random(seed)
    indices = header + 2047
    memory = [16, 2047, 256, 10, header, indices, indices + 256, indices + 512][:header]
    memory += [rng.getrandbits(32) for _ in range(2047 + 512)]
    records = {}
    for ordinal in range(case.count):
        row = case.source + ordinal * case.source_pitch
        records[ordinal] = tuple(memory[row : row + 3])
        if case.source_pitch >= 7:
            for high, low in product((0, 1), repeat=2):
                memory[row + 3 + 2 * high + low] = case.pointer(ordinal, high, low)
    return memory, records


def replay(case, tape, entry, mode, seed):
    p, address, _ = entry
    for header, model in ((7, frozen_problem), (8, problem)):
        memory, records = make_image(case, seed, header)
        rng = random.Random(seed ^ 873)
        # Every lane independently visits every reachable row and selector pair.
        for ordinal, high, low in product(range(case.count), (0, 1), (0, 1)):
            rows = [(ordinal + lane) % case.count for lane in range(V)]
            h = [high ^ (lane & 1) for lane in range(V)]
            l = [low ^ ((lane >> 1) & 1) for lane in range(V)]
            machine = model.Machine(memory.copy(), tape, model.DebugInfo({}))
            scratch = machine.cores[0].scratch
            scratch[:V] = [case.source + row * case.source_pitch for row in rows]
            for lane, row in enumerate(rows):
                scratch[V + lane] = (rng.getrandbits(32) & ~1) | (h[lane] ^ (records[row][0] & 1))
                scratch[2 * V + lane] = (rng.getrandbits(32) & ~1) | (l[lane] ^ (records[row][1 + h[lane]] & 1))
                scratch[3 * V + lane] = HOME + lane
                scratch[4 * V + lane] = SINK + lane
            scratch[5 * V : 6 * V + 3] = range(HOME - 3, HOME + V)
            machine.run()
            assert machine.cycle == len(tape)
            expected_memory = memory.copy()
            if mode == "wide-bank":
                for lane in WIDE_LANES:
                    dst = HOME + lane - (2 * h[lane] + l[lane])
                    row = case.source + rows[lane] * case.source_pitch
                    following = case.source + rows[lane + 1] * case.source_pitch
                    expected_memory[dst : dst + V] = memory[row + 3 : row + V] + memory[following : following + 3]
            for lane, row in enumerate(rows):
                pointer = case.pointer(row, h[lane], l[lane])
                assert scratch[address + lane] == pointer
                dest = p.outputs[-1][0][lane]
                assert scratch[dest : dest + V] == memory[pointer : pointer + V]
                if mode == "bank" or (mode == "wide-bank" and lane not in WIDE_LANES):
                    # The sink sees the last of the inactive overwrites.
                    expected_memory[HOME + lane] = pointer
                    if not (h[lane] and l[lane]):
                        expected_memory[SINK + lane] = case.pointer(row, 1, 1)
            assert machine.mem == expected_memory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=0.3)
    args = parser.parse_args()
    dense = Continuation(2104, 400, 8, 4, 4)
    wide = Continuation(2104, 400, 8, 8, 4)
    for h in (7, 8):
        memory, _ = make_image(wide, 14, h)
        table = dict(enumerate(memory))
        assert wide.discover(table, (h + 2047, len(memory))) is False  # target belongs to Tree
        assert wide.discover(table, (h, len(memory)))
        table[wide.source + 5] += 1
        assert not wide.discover(table, (h, len(memory)))
        assert not dense.discover(table, (h, len(memory)))
    ready = all(
        wide.discover(dict(enumerate(memory)), (h, len(memory)))
        for h in (7, 8)
        for memory, _ in (make_image(wide, 14, h),)
    )
    assert ready
    for paid in (False, True):
        entries = {
            name: compile_arm(dense if name == "arithmetic" else wide, name, paid=paid)
            for name in (("arithmetic", "scalar-select", "bank", "wide-bank") if ready else ("arithmetic",))
        }
        arms = [(name, {name: value}) for name, value in entries.items()]
        arms.append(("open", entries))
        for arm, options in arms:
            choice, tape, receipt = schedule({n: e[0] for n, e in options.items()}, args.budget)
            entry = entries[choice]
            for seed in (3, 123, 9241):
                replay(dense if choice == "arithmetic" else wide, tape, entry, choice, seed)
            print(
                json.dumps(
                    dict(
                        charged_bank_addresses=paid,
                        arm=arm,
                        selected=choice,
                        budget=args.budget,
                        issue=dict(Counter(op.engine for op in entry[0].ops)),
                        address_roles=entry[2],
                        scratch_words=entry[0].next_word,
                        cases_per_abi_per_seed=32,
                        scope="pre-staged typed input records",
                        **receipt,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
