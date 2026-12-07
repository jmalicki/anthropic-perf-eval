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

if not __debug__:
    raise RuntimeError("record continuation verification requires Python assertions; run without -O")

helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "product-record-placement" / "compare.py"))
Program = helpers["Program"]
V = 8
HOME = 2304
SINK = HOME + 16
WIDE_LANES = (0, 4)


def precedences(program, idx):
    """A same-cycle store-order edge is valid when issue order breaks ties."""
    weak = getattr(program, "store_order", {}).get(idx, ())
    return {j: 0 for j in weak} | {j: 1 for j in program.ops[idx].parents}


def path_windows(edges):
    heads = []
    for pred in edges:
        heads.append(max((heads[j] + lag for j, lag in pred.items()), default=0))
    tails = [0] * len(edges)
    for i in reversed(range(len(edges))):
        for j, lag in edges[i].items():
            tails[j] = max(tails[j], tails[i] + lag)
    return heads, tails, max(heads) + 1


def schedule(programs, budget, *, symmetry=None, resource_windows=True, choice_floor=False, model_path=None):
    capacity = problem.SLOT_LIMITS
    hints = {}
    for name, program in programs.items():
        busy = Counter()
        times = []
        for i, op in enumerate(program.ops):
            tick = max((times[j] + lag for j, lag in precedences(program, i).items()), default=0)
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
    floors = []
    for label, program in programs.items():
        active = choices[label] = model.new_bool_var(label)
        model.add_hint(active, label == incumbent)
        chosen_times = times[label] = [
            model.new_int_var(0, horizon - 1, f"{label}{i}") for i in range(len(program.ops))
        ]
        edges = [precedences(program, i) for i in range(len(program.ops))]
        if resource_windows or choice_floor:
            heads, tails, window_floor = issue_windows(edges, [op.engine for op in program.ops], capacity)
            floors.append(max(window_floor, max(a + b + 1 for a, b in zip(heads, tails, strict=True))))
        if not resource_windows:
            heads, tails, window_floor = path_windows(edges)
        counts = Counter(op.engine for op in program.ops)
        port_floor = max((n + capacity[engine] - 1) // capacity[engine] for engine, n in counts.items())
        model.add(end >= max(window_floor, port_floor)).only_enforce_if(active)
        for i, op in enumerate(program.ops):
            tick = chosen_times[i]
            model.add(tick >= heads[i]).only_enforce_if(active)
            model.add_hint(tick, hints[label][i] if label == incumbent else 0)
            tasks[op.engine].append(model.new_optional_fixed_size_interval_var(tick, 1, active, f"{label}:{i}"))
            model.add(end >= tick + tails[i] + 1).only_enforce_if(active)
            for j, lag in edges[i].items():
                model.add(tick >= chosen_times[j] + lag).only_enforce_if(active)
    model.add_exactly_one(choices.values())
    model.add_hint(end, horizon)
    for engine, intervals in tasks.items():
        model.add_cumulative(intervals, [1] * len(intervals), capacity[engine])
    model.minimize(end)
    if choice_floor:
        # Every legal schedule chooses one arm. A minimum over their proven
        # resource/path lower bounds therefore holds without a presence guard.
        model.add(end >= min(floors))
    if model_path is not None and not model.export_to_file(str(model_path)):
        raise ValueError(f"model export failed: {model_path}")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    if symmetry is not None:
        solver.parameters.symmetry_level = symmetry
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(solver.status_name(status))
    name = next(n for n, v in choices.items() if solver.value(v))
    ticks = [solver.value(x) for x in times[name]]
    tape = [{} for _ in range(solver.value(end))]
    for i, op in enumerate(programs[name].ops):
        assert all(ticks[j] + lag <= ticks[i] for j, lag in precedences(programs[name], i).items())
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
            branches=solver.num_branches,
            hint_cycles=horizon,
            global_choice_floor=min(floors) if choice_floor else None,
            variables=len(model.proto.variables),
            constraints=len(model.proto.constraints),
        ),
    )


@dataclass(frozen=True)
class Continuation:
    source: int
    output: int
    count: int
    source_pitch: int
    target_pitch: int
    transposed_fields: bool = False

    def field(self, high, low):
        return 3 + (2 * low + high if self.transposed_fields else 2 * high + low)

    def in_slot(self, ordinal, slot):
        high, low = divmod(slot, 2)
        return self.pointer(ordinal, low, high) if self.transposed_fields else self.pointer(ordinal, high, low)

    def pointer(self, ordinal, high, low):
        return self.output + self.target_pitch * (4 * ordinal + 2 * high + low)

    def discover(self, recorded, bounds):
        """Check all reachable branches and the whole load window before opening the arm."""
        if self.source_pitch < 7 or self.count <= 0:
            return False
        row_footprints, live_fields, target_reads = set(), set(), set()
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
                key = row + self.field(high, low)
                if recorded.get(key) != target or not bounds[0] <= target <= bounds[1] - V:
                    return False
                target_reads.update(range(target, target + V))
        return not row_footprints & target_reads


class Slice(Program):
    def scalar(self, engine, opcode, *sources):
        return self.emit(engine, (opcode, self.reserve(1), *sources))

    def store(self, addr, word, prior, *, wide=False):
        self.emit("store", ("vstore" if wide else "store", addr, word))
        self.ops[-1].parents.update(prior)
        return len(self.ops) - 1


def bank_columns(wide_lanes):
    # A separate sink for each lane makes discarded writes independent.
    sinks = [SINK + i * V for i in range(V)]
    low_yes = [HOME + i - (i in wide_lanes) for i in range(V)]
    low_no = [HOME + i if i in wide_lanes else sinks[i] for i in range(V)]
    return sinks, low_yes, low_no


def paired_bank(p, records, high, low, paid, wide_lanes):
    """Transpose selected fields into one VLOAD using two-word conditional views."""
    if not wide_lanes or any(b - a < 2 for a, b in zip(wide_lanes, wide_lanes[1:])):
        raise ValueError("wide homes must be ordered and at least two words apart")
    if wide_lanes[0] < 0 or wide_lanes[-1] + 1 >= V:
        raise ValueError("each shifted source needs a following initialized record")
    p.wide_lanes = wide_lanes
    columns = []
    for i, column in enumerate(bank_columns(wide_lanes)):
        base = p.reserve(V) if paid else (4 + i) * V
        if paid:
            for lane, word in enumerate(column):
                p.emit("load", ("const", base + lane, word))
        columns.append(base)
    sink, low_yes, low_no = columns
    primary = p.vector("vselect", low, low_yes, low_no)
    override = p.vector("vselect", high, primary, sink)
    high_dest = p.vector("vselect", high, low_yes, sink)
    p.store_order = {}

    def ordered(dest, source, predecessors, wide=False):
        i = p.store(dest, source, (), wide=wide)
        p.store_order[i] = predecessors
        return i

    wide_ends = []
    for lane in wide_lanes:
        first = ordered(primary + lane, records[lane] + 3, wide_ends[-1:], wide=True)
        wide_ends.append(ordered(override + lane, records[lane] + 5, [first], wide=True))
    scalar_done = []
    for lane in range(V):
        if lane in wide_lanes:
            continue
        # Wait only for the wide writes whose guarded footprint can hit this home.
        prior = [e for w, e in zip(wide_lanes, wide_ends, strict=True) if w - 1 <= lane < w + V][-1:]
        for field, addr in enumerate((low_yes, primary, high_dest, override), 3):
            prior = [ordered(addr + lane, records[lane] + field, prior)]
        scalar_done.extend(prior)
    address = p.reserve(V)
    # The reload needs HOME even when lane zero uses scalar stores.
    home_ptr = low_no if 0 in wide_lanes else low_yes
    p.emit("load", ("vload", address, home_ptr))
    p.ops[-1].parents.update([*scalar_done, *wide_ends])
    return address


def compile_arm(case, mode, *, paid, wide_lanes=(0, 2, 4, 6)):
    p = Slice(warm=False)
    p.input_words = p.next_word = 8 * V
    v, c = p.vector, p.const
    source = 0
    high_state, low_state, home, sink = V, 2 * V, 3 * V, 4 * V
    wide = mode == "wide-bank"
    if wide:
        home = 5 * V + 3
    if paid and mode in ("bank", "wide-bank", "bank-first"):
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
    if mode != "arithmetic" and case.transposed_fields:
        # The low physical field bit can be the earlier program predicate.
        high, low = low, high
    if mode == "arithmetic":
        scale = (4 * case.target_pitch) // case.source_pitch
        assert scale * case.source_pitch == 4 * case.target_pitch
        bias = (case.output - scale * case.source) & 0xFFFFFFFF
        selected = v("vselect", high, c(bias + 2 * case.target_pitch), c(bias))
        high_cursor = v("multiply_add", source, c(scale), selected)
        address = v("multiply_add", low, c(case.target_pitch), high_cursor)
    elif mode in ("scalar-select", "hybrid", "registers", "bank-first"):
        # A scalar read may choose any field at compile time. Either predicate
        # may select the first pair regardless of the physical record layout.
        if case.transposed_fields:
            high, low = low, high
        early, late = (low, high) if mode == "scalar-select" else (high, low)
        offsets = [
            case.field(*((second, first) if mode == "scalar-select" else (first, second)))
            for second, first in product(range(2), repeat=2)
        ]
        if mode == "bank-first":
            on_first = v("vselect", early, home, sink)
            on_late = v("vselect", late, home, sink)
            on_both = v("vselect", late, on_first, sink)
            final = []
            for lane, row in enumerate(records):
                prior = set()
                for off, dst in zip(offsets, (home, on_first, on_late, on_both), strict=True):
                    prior = {p.store(dst + lane, row + off, prior)}
                final.extend(prior)
            address = p.reserve(V)
            p.emit("load", ("vload", address, home))
            p.ops[-1].parents.update(final)
        elif mode == "registers":
            cols = [p.reserve(V) for _ in offsets]
            for off, col in zip(offsets, cols, strict=True):
                for lane, row in enumerate(records):
                    p.emit("alu", ("|", col + lane, row + off, row + off))
            no = v("vselect", early, cols[1], cols[0])
            yes = v("vselect", early, cols[3], cols[2])
            address = v("vselect", late, yes, no)
        else:
            no, yes, address = (p.reserve(V) for _ in range(3))
            for lane, row in enumerate(records):
                for ix, out in enumerate((no, yes)):
                    p.emit(
                        "flow", ("select", out + lane, early + lane, row + offsets[2 * ix + 1], row + offsets[2 * ix])
                    )
            if mode == "hybrid":
                p.emit("flow", ("vselect", address, late, yes, no))
            else:
                for lane in range(V):
                    p.emit("flow", ("select", address + lane, late + lane, yes + lane, no + lane))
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
    elif mode == "paired-bank":
        address = paired_bank(p, records, high, low, paid, wide_lanes)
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
                memory[row + case.field(high, low)] = case.pointer(ordinal, high, low)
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
            if mode == "paired-bank":
                for i, column in enumerate(bank_columns(p.wide_lanes), 4):
                    scratch[i * V : (i + 1) * V] = column
            machine.run()
            assert machine.cycle == len(tape)
            expected_memory = memory.copy()
            bank_high, bank_low = (l, h) if case.transposed_fields else (h, l)
            if mode == "paired-bank":
                sinks, _, _ = bank_columns(p.wide_lanes)
                for lane in p.wide_lanes:
                    a = case.source + rows[lane] * case.source_pitch
                    b = case.source + rows[lane + 1] * case.source_pitch
                    pair = memory[a : a + V] + memory[b : b + V]
                    base = HOME + lane - bank_low[lane]
                    expected_memory[base : base + V] = pair[3 : 3 + V]
                    dst = base if bank_high[lane] else sinks[lane]
                    expected_memory[dst : dst + V] = pair[5 : 5 + V]
                for lane in range(V):
                    if lane in p.wide_lanes:
                        continue
                    for selected, active in enumerate(
                        (True, bank_low[lane], bank_high[lane], bank_low[lane] and bank_high[lane])
                    ):
                        dest = HOME + lane if active else sinks[lane]
                        expected_memory[dest] = case.in_slot(rows[lane], selected)
            if mode == "wide-bank":
                for lane in WIDE_LANES:
                    dst = HOME + lane - (2 * bank_high[lane] + bank_low[lane])
                    row = case.source + rows[lane] * case.source_pitch
                    following = case.source + rows[lane + 1] * case.source_pitch
                    expected_memory[dst : dst + V] = memory[row + 3 : row + V] + memory[following : following + 3]
            for lane, row in enumerate(rows):
                pointer = case.pointer(row, h[lane], l[lane])
                assert scratch[address + lane] == pointer
                dest = p.outputs[-1][0][lane]
                assert scratch[dest : dest + V] == memory[pointer : pointer + V]
                if mode in ("bank", "bank-first") or (mode == "wide-bank" and lane not in WIDE_LANES):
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
