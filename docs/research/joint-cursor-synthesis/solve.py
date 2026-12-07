"""Jointly select physical layouts and paid cursor sources for a complete reduced program."""

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
from itertools import product
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model

import problem
from scripts.kernel_lift import CAP, Graph, check_schedule, scratch_edges
from scripts.research.fixed_instruction_control import solve_fixed
from scripts.research.scratch_order_cut import decode
from scripts.reschedule_kernel import emit, greedy
from upstream.tests import frozen_problem

ROWS = (2, 4, 8)
V = 8
QUERIES = 8
RAW_WORDS = sum(3 * n for n in ROWS)
RAW_BLOCKS = (RAW_WORDS + V - 1) // V
MODES = ("rank", "anchor", -2, -1, 1, 2)
ENGINES = tuple(CAP)
WEIGHT = 10_000


@dataclass
class Layout:
    capacity: int
    starts: list[list[int]]
    modes: list[str | int]
    pitch: list[int]
    tagged_delta: list[list[int]]
    blocks: list[int]


def assert_layout(layout):
    assert layout.capacity > 0 and layout.capacity % V == 0
    assert len(layout.starts) == len(layout.pitch) == 3
    assert len(layout.modes) == len(layout.tagged_delta) == 2
    assert all(mode in MODES for mode in layout.modes)
    assert all(3 <= abs(pitch) <= 8 for pitch in layout.pitch)
    used = set()
    for depth, starts in enumerate(layout.starts):
        assert len(starts) == ROWS[depth]
        width = 3 + (depth < 2 and layout.modes[depth] == "anchor")
        for start in starts:
            assert 0 <= start <= layout.capacity - V
            live = set(range(start, start + width))
            assert used.isdisjoint(live)
            used.update(live)
        if depth == 0 or layout.modes[depth - 1] == "rank":
            assert starts == [starts[0] + ordinal * layout.pitch[depth] for ordinal in range(ROWS[depth])]
    assert sorted({word // V for word in used}) == layout.blocks
    for level, mode in enumerate(layout.modes):
        for row, bit in product(range(ROWS[level]), (0, 1)):
            if mode == "rank":
                continue
            parent = layout.starts[level][row]
            child = layout.starts[level + 1][2 * row + bit]
            if mode == "anchor":
                delta = layout.tagged_delta[level][1]
                assert 3 <= abs(delta) <= 8
                assert child == layout.starts[level + 1][2 * row] + bit * delta
            else:
                assert child == parent * mode + layout.tagged_delta[level][bit]


def template_counts(anchors, directs, ranks, tracked_first_rank, blocks):
    """Whole emitted workload, including raw capture and per-block staging."""
    total = dict(
        alu=RAW_WORDS + QUERIES * 11,
        valu=3 + QUERIES,
        load=9 + RAW_BLOCKS + 4 * QUERIES,
        store=blocks + QUERIES,
        flow=RAW_BLOCKS + 1 + blocks + QUERIES,
    )
    for i, (anchor, direct, rank) in enumerate(zip(anchors, directs, ranks, strict=True)):
        total["alu"] += direct
        total["load"] += anchor + 2 * direct + rank
        total["valu"] += anchor + 3 * direct + 2 * rank + QUERIES
        total["flow"] += ROWS[i] * anchor + (QUERIES + 2) * direct + rank
    total["valu"] += QUERIES * (tracked_first_rank + ranks[1])
    return total


def template_lower_bound(capacity, arm):
    """Price every cursor menu after dropping detailed placement restrictions."""
    scores = []
    for modes in product(MODES, repeat=2):
        if arm == "original" and modes != ("rank", "rank"):
            continue
        if arm == "two-anchors" and modes != ("anchor", "anchor"):
            continue
        if arm == "direct-first" and modes[0] not in MODES[2:]:
            continue
        if arm == "anchor-first" and modes[0] != "anchor":
            continue
        anchors = [mode == "anchor" for mode in modes]
        ranks = [mode == "rank" for mode in modes]
        live = RAW_WORDS + sum(n for n, anchor in zip(ROWS[:2], anchors, strict=True) if anchor)
        if live > capacity - V + (4 if any(anchors) else 3):
            continue
        blocks = (live + V - 1) // V
        counts = template_counts(anchors, [mode in MODES[2:] for mode in modes], ranks, any(ranks), blocks)
        floor = max((count + CAP[engine] - 1) // CAP[engine] for engine, count in counts.items())
        scores.append(WEIGHT * floor + sum(counts.values()))
    return min(scores, default=None)


def solve_layout(capacity, arm, budget):
    g = geometry(capacity, arm)
    g.model.minimize(WEIGHT * g.floor + sum(g.costs.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(g.model)
    rc = {
        "status": solver.status_name(status),
        "independent_lower_bound": template_lower_bound(capacity, arm),
        "budget": budget,
        "deterministic_time": solver.response_proto.deterministic_time,
        "best_bound": solver.best_objective_bound,
    }
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return rc, None
    layout = g.layout(solver)
    rc.update(
        layout=asdict(layout),
        floor=solver.value(g.floor),
        counts={k: solver.value(v) for k, v in g.costs.items()},
        objective=solver.objective_value,
    )
    if rc["independent_lower_bound"] is not None:
        assert rc["objective"] >= rc["independent_lower_bound"]
    return rc, layout


@dataclass
class Geometry:
    capacity: int
    model: cp_model.CpModel
    pick: list
    starts: list
    pitch: list
    delta: list
    occupied: list
    field_blocks: dict
    block_members: list
    floor: cp_model.IntVar
    costs: dict

    def layout(self, solver):
        result = Layout(
            self.capacity,
            [[solver.value(x) for x in rows] for rows in self.starts],
            [next(mode for mode, b in transitions.items() if solver.value(b)) for transitions in self.pick],
            [solver.value(x) for x in self.pitch],
            [[solver.value(x) for x in pair] for pair in self.delta],
            [b for b, use in enumerate(self.occupied) if solver.value(use)],
        )
        assert_layout(result)
        return result


def geometry(capacity, arm):
    model = cp_model.CpModel()
    pick = [{mode: model.new_bool_var(f"t{d}_{mode}") for mode in MODES} for d in range(2)]
    for transitions in pick:
        model.add_exactly_one(transitions.values())
        if arm == "original":
            model.add(transitions["rank"] == 1)
        if arm == "two-anchors":
            model.add(transitions["anchor"] == 1)
    if arm == "direct-first":
        model.add(sum(pick[0][mode] for mode in MODES[2:]) == 1)
    if arm == "anchor-first":
        model.add(pick[0]["anchor"] == 1)
    starts = [[model.new_int_var(0, capacity - V, f"start{d}_{r}") for r in range(n)] for d, n in enumerate(ROWS)]
    pitch_domain = cp_model.Domain.from_values(list(range(-8, -2)) + list(range(3, 9)))
    pitch = [model.new_int_var_from_domain(pitch_domain, f"pitch{d}") for d in range(3)]
    delta = [[model.new_int_var(-3 * capacity, 3 * capacity, f"delta{d}_{b}") for b in (0, 1)] for d in range(2)]
    cells, blocks_members = [], [[] for _ in range(capacity // V)]
    field_blocks = {}
    for d, rows in enumerate(starts):
        anchor = pick[d]["anchor"] if d < 2 else None
        for i, start in enumerate(rows):
            rank_row = model.add(start == rows[0] + i * pitch[d])
            if d > 0:
                rank_row.only_enforce_if(pick[d - 1]["rank"])
            for field in range(3 + (anchor is not None)):
                missing = -(len(cells) + 1) * V
                cell = model.new_int_var(missing, capacity - 1, f"cell{d}_{i}_{field}")
                place = model.add(cell == start + field)
                if field == 3:
                    place.only_enforce_if(anchor)
                    model.add(cell == missing).only_enforce_if(~anchor)
                cells.append(cell)
                block = model.new_int_var(missing // V, capacity // V - 1, f"block{d}_{i}_{field}")
                model.add_division_equality(block, cell, V)
                field_blocks[d, i, field] = block
                for b, members in enumerate(blocks_members):
                    here = model.new_bool_var(f"here{d}_{i}_{field}_{b}")
                    model.add(block == b).only_enforce_if(here)
                    model.add(block != b).only_enforce_if(~here)
                    members.append(here)
    model.add_all_different(cells)
    # An eight-word read starts at most at capacity - 8. Even its
    # widest live record can use no word above capacity - 5.
    live_words = RAW_WORDS + sum(ROWS[d] * pick[d]["anchor"] for d in range(2))
    model.add(live_words <= capacity - 4)
    occupied = []
    for identities in blocks_members:
        used = model.new_bool_var("used_block")
        model.add_max_equality(used, identities)
        occupied.append(used)
    model.add(V * sum(occupied) >= live_words)

    for d, modes in enumerate(pick):
        model.add_linear_expression_in_domain(delta[d][1], pitch_domain).only_enforce_if(modes["anchor"])
        for row in range(ROWS[d]):
            model.add(starts[d + 1][2 * row + 1] == starts[d + 1][2 * row] + delta[d][1]).only_enforce_if(
                modes["anchor"]
            )
            for mode, bit in product(MODES[2:], (0, 1)):
                model.add(starts[d + 1][2 * row + bit] == starts[d][row] * mode + delta[d][bit]).only_enforce_if(
                    modes[mode]
                )

    first_rank = model.new_bool_var("produce_first_rank")
    model.add_max_equality(first_rank, [pick[0]["rank"], pick[1]["rank"]])
    costs = template_counts(
        [m["anchor"] for m in pick],
        [sum(m[k] for k in MODES[2:]) for m in pick],
        [m["rank"] for m in pick],
        first_rank,
        sum(occupied),
    )
    floor = model.new_int_var(0, 1000, "issue_floor")
    for engine in ENGINES:
        model.add(costs[engine] <= CAP[engine] * floor)
    return Geometry(capacity, model, pick, starts, pitch, delta, occupied, field_blocks, blocks_members, floor, costs)


class Lower:
    def __init__(self):
        self.scratch = 1
        self.code = []
        self.setup_writes = {}
        self.field_writes = {}
        self.query_reads = {}
        self.query_starts = []

    def reg(self, words=1):
        begin = self.scratch
        self.scratch += words
        if self.scratch > problem.SCRATCH_SIZE:
            raise ValueError("fixture scratch exhausted")
        return begin

    def op(self, engine, opcode, *args):
        self.code.append({engine: [(opcode, *args)]})
        return len(self.code) - 1

    def const(self, value):
        reg = self.reg()
        self.op("load", "const", reg, value)
        return reg

    def get(self, base, vector=False):
        dest = self.reg(16 if vector else 1)
        self.op("load", "vload" if vector else "load", dest, base)
        return dest

    def add_off(self, base, delta, dest=None):
        if dest is None:
            dest = self.reg()
        self.op("flow", "add_imm", dest, base, delta)
        return dest

    def broadcast(self, reg):
        dest = self.reg(V)
        self.op("valu", "vbroadcast", dest, reg)
        return dest

    def vconst(self, k):
        return self.broadcast(self.const(k))

    def alu(self, opcode, left, right, words=1):
        dest = self.reg(words)
        self.op("alu", opcode, dest, left, right)
        return dest

    def fma(self, a, b, c):
        dest = self.reg(V)
        self.op("valu", "multiply_add", dest, a, b, c)
        return dest

    def select(self, bit, left, right):
        dest = self.reg(V)
        self.op("flow", "vselect", dest, bit, left, right)
        return dest

    def packet(self, ptr, level):
        self.query_reads[len(self.code)] = level
        return self.get(ptr, vector=True)

    def lower(self, layout):
        source, bank, values = [self.get(self.const(h)) for h in (4, 5, 6)]
        one, two = self.const(1), self.vconst(2)
        source_regs = [self.get(self.add_off(source, b * V), vector=True) for b in range(RAW_BLOCKS)]
        packs = {block: self.reg(V) for block in layout.blocks}
        q = 0
        for level, starts in enumerate(layout.starts):
            for i, p in enumerate(starts):
                for field in range(3):
                    b, lane = divmod(p + field, V)
                    ref, off = divmod(q, V)
                    self.field_writes[level, i, field] = self.op("alu", "+", packs[b] + lane, source_regs[ref] + off, 0)
                    q += 1
                if level < 2 and layout.modes[level] == "anchor":
                    b, lane = divmod(p + 3, V)
                    self.field_writes[level, i, 3] = len(self.code)
                    self.add_off(bank, layout.starts[level + 1][2 * i], dest=packs[b] + lane)
        for block, pack in packs.items():
            self.setup_writes[block] = self.op("store", "vstore", self.add_off(bank, block * V), pack)
        m0 = self.vconst(layout.pitch[0])
        base0 = self.broadcast(self.add_off(bank, layout.starts[0][0]))
        helpers = []
        for i, mode in enumerate(layout.modes):
            if mode == "rank":
                helpers.append(
                    (self.vconst(layout.pitch[i + 1]), self.broadcast(self.add_off(bank, layout.starts[i + 1][0])))
                )
            elif mode == "anchor":
                helpers.append((self.vconst(layout.tagged_delta[i][1]),))
            else:
                m = self.vconst(mode)
                relative = self.alu("*", bank, self.const(1 - mode))
                offs = [self.broadcast(self.add_off(relative, x)) for x in layout.tagged_delta[i]]
                helpers.append((m, *offs))
        for test in range(QUERIES):
            dest = self.add_off(values, test)
            self.query_starts.append(len(self.code))
            rank = self.alu("&", self.get(dest), one, V)
            address = self.fma(rank, m0, base0)
            packet = self.packet(address, 0)
            checksum = self.alu("+", self.alu("+", packet, packet + 1), packet + 2)
            for i, (mode, params) in enumerate(zip(layout.modes, helpers, strict=True)):
                bit = self.alu("&", packet, one, V)
                if "rank" in layout.modes[i:]:
                    rank = self.fma(rank, two, bit)
                if mode == "rank":
                    address = self.fma(rank, *params)
                elif mode == "anchor":
                    address = self.fma(bit, params[0], packet + 3)
                else:
                    m, low, high = params
                    address = self.fma(address, m, self.select(bit, high, low))
                packet = self.packet(address, i + 1)
                checksum = self.alu("^", checksum, self.alu("+", self.alu("+", packet, packet + 1), packet + 2))
            self.op("store", "store", dest, checksum)
        ops = decode(self.code, split_binary=False)
        assert all(o.index == o.cycle for o in ops)
        edges, raw = scratch_edges(ops)
        mem = {}
        for r, level in self.query_reads.items():
            for start in layout.starts[level]:
                for block in range(start // V, (start + V - 1) // V + 1):
                    if block in self.setup_writes:
                        mem[self.setup_writes[block], r] = 1
        edges.update({pair: max(1, edges.get(pair, 0)) for pair in mem})
        # All queries have the same shapes and disjoint input/output words and
        # scratch. Permuting complete query schedules can order their starts.
        for u, v in zip(self.query_starts, self.query_starts[1:]):
            edges[u, v] = 0
        return Graph(ops, edges, len(mem), raw, mem)


def expected(raw, rnd):
    row = rnd & 1
    out = 0
    offset = 0
    for n in ROWS:
        payload = raw[offset + 3 * row : offset + 3 * row + 3]
        out ^= sum(payload) & 0xFFFFFFFF
        row = 2 * row + (payload[0] & 1)
        offset += n * 3
    return out


def replay(layout, code):
    counts = {}
    for h, isa in ((7, frozen_problem), (8, problem)):
        bank = h + RAW_BLOCKS * V
        values = bank + layout.capacity
        header = [3, RAW_WORDS, QUERIES, 2, h, bank, values]
        if h == 8:
            header.append(values + QUERIES)
        trials = [(seed, None) for seed in (123, 9241, 1, 67)]
        trials += [(123, tuple(path)) for path in product((0, 1), repeat=3)]
        for seed, path in trials:
            rnd = random.Random(seed)
            raw = [rnd.getrandbits(32) for _ in range(RAW_BLOCKS * V)]
            init = [rnd.getrandbits(32) for _ in range(QUERIES)]
            if path is not None:
                first, b0, b1 = path
                raw[3 * first] = (raw[3 * first] & ~1) | b0
                child = (ROWS[0] + 2 * first + b0) * 3
                raw[child] = (raw[child] & ~1) | b1
                init = [(r & ~1) | first for r in init]
            entry = header + raw + [rnd.getrandbits(32) for _ in range(layout.capacity)] + init
            machine = isa.Machine(entry.copy(), code, isa.DebugInfo({}))
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            assert machine.mem[:bank] == entry[:bank]
            assert machine.mem[values:] == [expected(raw, rank) for rank in init]
            for block in set(range(layout.capacity // V)).difference(layout.blocks):
                start = bank + V * block
                assert machine.mem[start : start + V] == entry[start : start + V]
            offset = 0
            for level, starts in enumerate(layout.starts):
                for row, start in enumerate(starts):
                    address = bank + start
                    assert machine.mem[address : address + 3] == raw[offset : offset + 3]
                    offset += 3
                    if level < 2 and layout.modes[level] == "anchor":
                        assert machine.mem[address + 3] == bank + layout.starts[level + 1][2 * row]
            assert machine.cycle == len(code)
        counts[str(h)] = len(trials)
    return {"samples_by_header": counts, "charged": len(code)}


def measure(layout, expected_counts, budget, out):
    lower = Lower()
    graph = lower.lower(layout)
    counts = dict(Counter(o.engine for o in graph.ops))
    assert counts == expected_counts, (counts, expected_counts)
    hint = greedy(graph)
    original = lower.code
    assert not check_schedule(graph, hint)
    result = solve_fixed(graph, hint, original, budget, workers=1, seed=0, time_limit=180)
    code = result.pop("bundles", emit(graph, hint))
    result.pop("wall_seconds", None)
    charged = result.get("objective")
    assert len(code) == (max(hint) + 1 if charged is None else charged)
    samples = replay(layout, code)
    encoded = (json.dumps(code, separators=(",", ":"), sort_keys=True) + "\n").encode()
    out.write_bytes(encoded)
    return {
        "solver": result,
        "scratch": lower.scratch,
        "greedy": max(hint) + 1,
        "physical": samples,
        "tape_sha256": hashlib.sha256(encoded).hexdigest(),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--budget", type=float, default=4)
    p.add_argument("--clock-budget", type=float, default=2)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    receipt = {}
    common = ("original", "open", "direct-first", "two-anchors")
    for cap, arm in [(48, "anchor-first"), *product((48, 56), common)]:
        label = f"{cap}-{arm}"
        proof, layout = solve_layout(cap, arm, a.budget)
        if layout is not None:
            proof["paid"] = measure(layout, proof["counts"], a.clock_budget, a.output / f"{label}.json")
        receipt[label] = proof
        print(label, proof["status"], proof.get("counts"), flush=True)
        (a.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
