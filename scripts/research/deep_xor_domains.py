"""Select XOR-domain providers for the D8/D9 tails and replay the D10 handoff."""

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass
import hashlib
from itertools import product
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model

import problem
from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import C0, C1, C2, C3, C4, C5, MASK, key, signatures
from solver.count_bounds.providers import Work
from upstream.tests import frozen_problem as frozen

WIDTH = frozen.VLEN
LEVELS = (9, 10)
START = {depth: (1 << depth) - 1 for depth in LEVELS}
PUBLIC_PIN = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
NATIVE_PINS = {
    7: "b44dd6760716cf3b6643e8f4434377a70823f90c60f8d065a167d12a22ce4980",
    8: "440ab777545f8823e1f1303a8f0387b2f6a2ff01a3ca93debde11bcfbd442ed7",
}
TRUE_TAILS = {"tail true from e^C5", "tail true from shift^C5", "tail restore lazy"}


@dataclass(frozen=True)
class Boundary:
    """All tags are masks relative to the canonical value of the port."""

    level: int
    lanes: int
    retained_normalization: bool = False
    exact_true_port: bool = False
    read_only_tree: bool = False
    preencoded_input: bool = False


@dataclass(frozen=True)
class Choice:
    state_mask: int
    node_mask: int
    node_provider: str
    parity: str
    work: Work
    setup: Work = Work()
    shared_setup: str | None = None


def choices(boundary):
    """Count distinct conversions, including conditional shared table setup."""
    if boundary.lanes <= 0 or boundary.lanes % WIDTH or boundary.level not in LEVELS:
        raise ValueError("expected positive complete SIMD groups at D9 or D10")
    if boundary.retained_normalization and boundary.preencoded_input:
        raise ValueError("retained raw-tree consumer and alternate entry ABI cannot coincide")
    desired_masks = (0,) if boundary.exact_true_port or boundary.retained_normalization else (0, C5)
    raw_mask = C5 if boundary.preencoded_input else 0
    for state_mask, provider in product(desired_masks, ("identity", "private", "in-place")):
        if (state_mask == raw_mask) != (provider == "identity"):
            continue
        if provider == "in-place" and (boundary.read_only_tree or boundary.preencoded_input):
            continue
        # D9 already selects an addend, so lazy parity just swaps its arms.
        # D10 uses the parity itself as the FMA addend.
        parity_options = ["true"] if state_mask == 0 else ["swap"] if boundary.level == 9 else ["xor-bit", "select-bit"]
        for parity in parity_options:
            private = int(provider == "private")
            normalize = int(state_mask == 0 and not boundary.retained_normalization)
            yield Choice(
                state_mask,
                state_mask,
                provider,
                parity,
                Work(valu=private + normalize + int(parity == "xor-bit"), load=WIDTH, flow=int(parity == "select-bit")),
                Work(
                    valu=(2 << boundary.level) // WIDTH,
                    load=(4 << boundary.level) // WIDTH,
                    store=(2 << boundary.level) // WIDTH,
                )
                if provider == "in-place"
                else Work(),
                f"D{boundary.level}:encoded-tree" if provider == "in-place" else None,
            )


def select(boundaries, *, require_providers=None):
    """Minimize paid XOR-domain work, with LOAD/STORE/FLOW as exact tie-breaks.

    One option is picked per live SIMD group. Each shared producer is paid once
    irrespective of how many groups use it. LOAD includes both data gathers.
    Common hash and route work is omitted. The counts don't impose a calendar.
    """
    model = cp_model.CpModel()
    selected, setup_users, setup_work = [], {}, {}
    for boundary in boundaries:
        options = list(choices(boundary))
        groups = boundary.lanes // WIDTH
        restrictions = (require_providers or {}).get(boundary.level)
        row = {}
        for choice in options:
            if restrictions is not None and choice.node_provider not in restrictions:
                continue
            count = model.NewIntVar(0, groups, f"D{boundary.level}/{choice}")
            row[choice] = count
            if choice.shared_setup:
                setup_users.setdefault(choice.shared_setup, []).append(count)
                setup_work[choice.shared_setup] = choice.setup
        model.Add(sum(row.values()) == groups)
        selected.append(row)
    terms = [(choice.work, count) for row in selected for choice, count in row.items()]
    for name, counts in setup_users.items():
        active = model.NewBoolVar(name)
        model.Add(sum(counts) >= 1).OnlyEnforceIf(active)
        model.Add(sum(counts) == 0).OnlyEnforceIf(active.Not())
        terms.append((setup_work[name], active))

    objectives = [sum(cost.resources()[index] * count for cost, count in terms) for index in range(4)]
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    for objective in objectives:
        model.Minimize(objective)
        status = solver.Solve(model)
        if status == cp_model.INFEASIBLE:
            return {"status": "INFEASIBLE"}
        if status != cp_model.OPTIMAL:
            raise ValueError("exact count search did not close")
        model.Add(objective == solver.Value(objective))
    plan = [{choice: solver.Value(count) for choice, count in row.items() if solver.Value(count)} for row in selected]
    return {"status": "OPTIMAL", "plan": plan, "resources": tuple(solver.Value(x) for x in objectives)}


class Emitter:
    def __init__(self):
        self.program = []
        self.top = 0
        self.constants = {}

    def allocate(self, words=WIDTH):
        address = self.top
        self.top += words
        return address

    def emit(self, engine, *slot):
        self.program.append({engine: [slot]})

    def constant(self, value):
        if value not in self.constants:
            scalar, vector = self.allocate(1), self.allocate()
            self.emit("load", "const", scalar, value)
            self.emit("valu", "vbroadcast", vector, scalar)
            self.constants[value] = vector
        return self.constants[value]

    def vector(self, opcode, *operands):
        output = self.allocate()
        self.emit("valu", opcode, output, *operands)
        return output

    def fma(self, value, coefficient, bias):
        return self.vector("multiply_add", value, self.constant(coefficient), self.constant(bias))

    def vselect(self, predicate, yes, no):
        result = self.allocate()
        self.emit("flow", "vselect", result, predicate, self.constant(yes), self.constant(no))
        return result

    def lazy_hash(self, mixed):
        head = self.fma(mixed, 4097, C0)
        head_shift = self.vector(">>", head, self.constant(19))
        middle = self.vector("^", self.vector("^", head, head_shift), self.constant(C1))
        left = self.fma(middle, 33, (C2 + C3) & MASK)
        right = self.fma(middle, 16896, (C2 << 9) & MASK)
        tail = self.fma(self.vector("^", left, right), 9, C4)
        return self.vector("^", tail, self.vector(">>", tail, self.constant(16)))

    def gather(self, pointers, lane):
        result = self.allocate()
        if lane is None:
            for index in range(WIDTH):
                self.emit("load", "load", result + index, pointers + index)
        else:
            buffer = self.allocate()
            for index in range(WIDTH):
                self.emit("load", "vload", buffer, pointers + index)
                self.emit("alu", "+", result + index, buffer + lane, self.constant(0))
        return result

    def encode_tree(self, header, level):
        address, window = self.allocate(1), self.allocate()
        mask = self.constant(C5)
        for offset in range(START[level], START[level] + (1 << level), WIDTH):
            self.emit("load", "const", address, header + offset)
            self.emit("load", "vload", window, address)
            self.emit("valu", "^", window, window, mask)
            self.emit("store", "vstore", address, window)


def lower(header, selected):
    """Build one VLEN group. All memory except declared warm input is raw on entry."""
    if header not in (7, 8) or len(selected) != 2:
        raise ValueError("expected a supported header and two selected boundaries")
    e = Emitter()
    root, d8_mix = e.allocate(), e.allocate()
    raw_d10 = None
    tagged_states = []
    mixed, index = d8_mix, root
    for level, choice in zip(LEVELS, selected):
        lazy = e.lazy_hash(mixed)
        state = lazy if choice.state_mask else e.vector("^", lazy, e.constant(C5))
        tagged_states.append(state)
        bit = e.vector("&", state, e.constant(1))
        if level == 9:
            # Public D9 uses a VLOAD start 4+i9 (payload lane3 on ABI7).
            bias = e.vselect(bit, 5, 6) if choice.parity == "swap" else e.vselect(bit, 6, 5)
            index = e.vector("multiply_add", index, e.constant(2), bias)
            pointer, lane = index, header - 4
        else:
            if choice.parity == "xor-bit":
                bit = e.vector("^", bit, e.constant(1))
            if choice.parity == "select-bit":
                bit = e.vselect(bit, 0, 1)
            # 2*(4+i9)+true_bit is the frozen original-tree address.
            raw_d10 = e.vector("multiply_add", index, e.constant(2), bit)
            pointer, lane = raw_d10, (None if header == 7 else 1)
        if choice.node_provider == "in-place":
            e.encode_tree(header, level)
        node = e.gather(pointer, lane)
        if choice.node_provider == "private":
            node = e.vector("^", node, e.constant(C5))
        if choice.node_provider == "in-place":
            e.encode_tree(header, level)
        mixed = e.vector("^", state, node)
    output = e.vector("^", e.lazy_hash(mixed), e.constant(C5))
    return e, (root, d8_mix), (index, raw_d10, mixed, output, *tagged_states)


def oracle(tree, index, mixed):
    h8 = frozen.myhash(mixed)
    i9 = 2 * index + 1 + (h8 & 1)
    h9 = frozen.myhash(h8 ^ tree[i9])
    i10 = 2 * i9 + 1 + (h9 & 1)
    x10 = h9 ^ tree[i10]
    return i9 + 4, i10 + 7, x10, frozen.myhash(x10), h8, h9


def replay(header, selected, cases, *, seeded_entries=(), warm_levels=()):
    e, inputs, outputs = lower(header, selected)
    if e.top > frozen.SCRATCH_SIZE:
        raise ValueError("scratch frame exceeds the machine")
    model = frozen if header == 7 else problem
    rng = random.Random(123891)
    paths = Counter()
    for tree, indices, words in (
        *seeded_entries,
        *(
            (
                [rng.getrandbits(32) for _ in range(2047)],
                rng.sample(range(255, 511), WIDTH),
                [rng.getrandbits(32) for _ in range(WIDTH)],
            )
            for _ in range(cases)
        ),
    ):
        initial = [rng.getrandbits(32) for _ in range(header)] + tree + [rng.getrandbits(32) for _ in range(16)]
        for level in warm_levels:
            for index in range(START[level], START[level] + (1 << level)):
                initial[header + index] ^= C5
        leased = [level for level, choice in zip(LEVELS, selected) if choice.node_provider == "in-place"]

        class FrameMachine(model.Machine):
            def step(self, bundle, core):
                for op in bundle.get("load", ()):
                    if op[0] in {"load", "vload"}:
                        address = core.scratch[op[2]]
                        width = WIDTH if op[0] == "vload" else 1
                        if not header <= address <= header + 2047 + 6 - width:
                            raise ValueError("read outside original tree and six disposable padding words")
                for op in bundle.get("store", ()):
                    address = core.scratch[op[1]]
                    if not any(
                        header + START[level] <= address and address + WIDTH <= header + START[level] + (1 << level)
                        for level in leased
                    ):
                        raise ValueError("write outside the exact temporary tree lease")
                super().step(bundle, core)

        m = FrameMachine(initial, e.program, model.DebugInfo({}))
        scratch = m.cores[0].scratch
        for address, values in zip(inputs, (indices, words)):
            scratch[address : address + WIDTH] = values
        m.run()
        expected = []
        for index, word in zip(indices, words):
            *ports, h8, h9 = oracle(tree, index, word)
            expected.append((*ports, h8 ^ selected[0].state_mask, h9 ^ selected[1].state_mask))
        if list(zip(*(scratch[reg : reg + WIDTH] for reg in outputs))) != expected or m.mem != initial:
            raise ValueError("mixed word, address, final hash or protected frame differs")
        paths.update(((row[0] - 5) & 1, (row[1] - 8) & 1) for row in expected)
    if len(paths) != 4:
        raise ValueError("branch polarity coverage is incomplete")
    return {
        "cycles": len(e.program),
        "scratch_extent": e.top,
        "issued": dict(Counter(engine for bundle in e.program for engine in bundle)),
        "cases": cases + len(seeded_entries),
        "paths": {str(k): v for k, v in paths.items()},
    }


def trace_entry(path, *, header, seed, donor=False):
    """Identify canonical full-width tails and original-node reads on a real capture."""
    instrs = json.loads(path.read_bytes())["instrs"]
    digest = hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()
    if digest != (PUBLIC_PIN if donor else NATIVE_PINS[header]):
        raise ValueError("expected the pinned public 861 or fixed-header 895 capture")
    model = frozen if header == 7 else problem
    old = random.getstate()
    try:
        random.seed(seed)
        tree = model.Tree.generate(10)
        inp = model.Input.generate(tree, 256, 16)
    finally:
        random.setstate(old)
    memory = model.build_mem_image(tree, inp)
    reference = {}
    final = list(model.reference_kernel2(memory.copy(), reference))[-1]
    expected, _ = signatures(tree, inp)
    items = 256
    watched = {(depth, item) for depth in LEVELS for item in range(items)}

    class Observer(model.Machine):
        tick = 0
        clobbered = set()
        loaded = {}
        tails = {}
        nodes = {}

        def step(self, bundle, core):
            pending = {}
            stores = set()
            pc = core.pc - 1
            for engine, slots in bundle.items():
                for issue, slot in enumerate(slots):
                    opcode = slot[0]
                    location = (self.tick, pc, engine, issue)
                    if engine == "store":
                        address = core.scratch[slot[1]]
                        stores.update(range(address, address + (WIDTH if opcode == "vstore" else 1)))
                    writes, reads = slot_effects(engine, slot)
                    for destination, width in writes:
                        for lane in range(width):
                            word = destination + lane
                            pending[word] = None
                            if engine == "load" and opcode in {"load", "load_offset", "vload"}:
                                offset = slot[3] if opcode == "load_offset" else 0
                                address = core.scratch[slot[2] + offset] + lane
                                pending[word] = (location, opcode, lane, address, address in self.clobbered)
                            if engine not in {"alu", "valu"} or opcode != "^":
                                continue
                            regs = [base + lane for base, _ in reads]
                            args = [core.scratch[reg] for reg in regs]
                            for label, depth, item in expected.get(key(opcode, *args), ()):
                                if (depth + 1, item) in watched and (label in TRUE_TAILS or label == "tail lazy XOR"):
                                    self.tails.setdefault((depth, item), {})[label] = location
                                if (depth, item) in watched and label == "node true and raw":
                                    raw = reference[depth, item, "node_val"]
                                    address = header + reference[depth, item, "idx"]
                                    found = [self.loaded.get(reg) for reg, arg in zip(regs, args) if arg == raw]
                                    reaching = [load for load in found if load and load[-2:] == (address, False)]
                                    if len(reaching) == 1:
                                        self.nodes[depth, item] = reaching[0]
            super().step(bundle, core)
            self.loaded.update(pending)
            self.clobbered.update(stores)
            self.tick += 1

    m = Observer(memory, instrs, model.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()
    values = slice(memory[6], memory[6] + 256)
    if m.mem[values] != final[values] or m.cycle != (861 if donor else 895):
        raise ValueError("capture failed frozen reference replay")
    if watched != m.nodes.keys() or any(
        not TRUE_TAILS.intersection(m.tails.get((level - 1, item), ())) for level, item in watched
    ):
        raise ValueError("missing true tails or an original raw node load")
    cells = []
    for depth, item in sorted(watched):
        if item < WIDTH:
            cells.append(
                {"depth": depth, "item": item, "tail": m.tails[depth - 1, item], "raw_node": m.nodes[depth, item]}
            )
    coverage = {}
    for depth in LEVELS:
        formats = Counter(f"{load[1]}:{load[2]}" for (rid, _), load in m.nodes.items() if rid == depth)
        coverage[depth] = {
            "raw_loads": formats,
            "distinct_tree_words": len({load[3] for (rid, _), load in m.nodes.items() if rid == depth}),
        }
    entry = (
        tree.values,
        [reference[8, item, "idx"] for item in range(WIDTH)],
        [reference[8, item, "val"] ^ reference[8, item, "node_val"] for item in range(WIDTH)],
    )
    return {
        "capture_sha256": digest,
        "seed": seed,
        "header": header,
        "cycles": m.cycle,
        "coverage": coverage,
        "group_0": cells,
    }, entry


def prove():
    """Prove the mask and coordinate rewrites, then reject one-slot raw joins."""
    import z3

    lazy, node, index = z3.BitVecs("lazy node idx", 32)
    constant = z3.BitVec("constant", 32)
    true = lazy ^ C5
    bit, true_bit = lazy & 1, true & 1
    d9_start = 2 * index + z3.If(bit != 0, z3.BitVecVal(5, 32), z3.BitVecVal(6, 32))
    i9 = 2 * index + 1 + true_bit
    equalities = {
        "matched masks cancel": lazy ^ (node ^ C5) == true ^ node,
        "correction commutes across XOR": (lazy ^ node) ^ C5 == true ^ node,
        "parity complement": 1 - bit == true_bit,
        "D9 arm swap": d9_start == i9 + 4,
        "D10 frozen pointer": 2 * (index + 4) + (1 - bit) == 7 + 2 * index + 1 + true_bit,
        "ABI8 lane-one read": 2 * (index + 4) + true_bit + 1 == 8 + 2 * index + 1 + true_bit,
    }
    for name, equation in equalities.items():
        solver = z3.Solver()
        solver.add(z3.Not(equation))
        if solver.check() != z3.unsat:
            raise ValueError(f"invalid identity: {name}")

    left, right, a, b, c, d = z3.Ints("left right a b c d")
    solver = z3.Solver()
    solver.add(255 <= left, left < right, right < 511, *(z3.And(0 <= x, x <= 1) for x in (a, b, c, d)))
    l9, r9 = 2 * left + 1 + a, 2 * right + 1 + b
    solver.add(z3.Or(l9 == r9, (2 * l9 + 1 + c) == (2 * r9 + 1 + d)))
    if solver.check() != z3.unsat:
        raise ValueError("distinct D8 roots may alias in an alleged disjoint level")

    def cdiv(x, y):
        x, y = z3.ZeroExt(1, x), z3.ZeroExt(1, y)
        return z3.Extract(31, 0, z3.UDiv(x + y - 1, y))

    def boolword(value):
        return z3.If(value, z3.BitVecVal(1, 32), z3.BitVecVal(0, 32))

    binary = (
        lambda a, b: a + b,
        lambda a, b: a - b,
        lambda a, b: a * b,
        z3.UDiv,
        cdiv,
        lambda a, b: a ^ b,
        lambda a, b: a & b,
        lambda a, b: a | b,
        lambda a, b: a << b,
        z3.LShR,
        z3.URem,
        lambda a, b: boolword(z3.ULT(a, b)),
        lambda a, b: boolword(a == b),
    )
    ternary = (lambda a, b, c: a * b + c, lambda a, b, c: z3.If(a != 0, b, c))
    checked = 0
    samples = (1, 2, 3, 8)
    for operations, arity in ((binary, 2), (ternary, 3)):
        for operation in operations:
            for args in product((lazy, node, constant), repeat=arity):
                if not {lazy, node}.issubset(args):
                    continue
                expression = operation(*args)
                solver = z3.Solver()
                for left, right in product(samples, repeat=2):
                    value = z3.substitute(expression, (lazy, z3.BitVecVal(left, 32)), (node, z3.BitVecVal(right, 32)))
                    solver.add(value == (left ^ right ^ C5))
                if solver.check() != z3.unsat:
                    raise ValueError(f"raw join not ruled out for {expression}")
                checked += 1
    return {
        "identities": list(equalities),
        "single_slot_raw_join_forms_excluded": checked,
        "nonzero_word_test_set": samples,
        "distinct_D8_roots_have_disjoint_descendants": True,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--native7", type=Path, required=True)
    parser.add_argument("--native8", type=Path, required=True)
    parser.add_argument("--cases", type=int, default=64)
    args = parser.parse_args()
    captures, entries = [], []
    for seed in (1, 123, 9241):
        for path, header, donor in ((args.public, 7, True), (args.native7, 7, False), (args.native8, 8, False)):
            capture, entry = trace_entry(path, header=header, seed=seed, donor=donor)
            captures.append(capture)
            if donor:
                entries.append(entry)

    def boundary_pair(lanes, **kwargs):
        return [Boundary(level, lanes, **kwargs) for level in LEVELS]

    profiles = {
        "fixed-exact-port": (boundary_pair(256, exact_true_port=True, read_only_tree=True), {}, ()),
        "fixed-private-ports": (boundary_pair(256, read_only_tree=True), {}, ()),
        "portable-retained-d9": ([Boundary(9, 256), Boundary(10, 256, retained_normalization=True)], {}, ()),
        "private-node-retag": (boundary_pair(256, read_only_tree=True), {9: {"private"}, 10: {"private"}}, ()),
        "charged-in-place": (boundary_pair(256), {9: {"in-place"}, 10: {"in-place"}}, ()),
        "ready-encoded-tree": (boundary_pair(256, preencoded_input=True), {}, LEVELS),
    }
    report = {"proof": prove(), "captures": captures, "profiles": {}}
    for name, (boundaries, restrictions, warm) in profiles.items():
        plan = select(boundaries, require_providers=restrictions)
        choices_for_group = [next(iter(row)) for row in plan["plan"]]
        if any(len(row) != 1 for row in plan["plan"]):
            raise ValueError("expected a homogeneous plan for replay")
        row = {
            "solver": plan["status"],
            "paid_arithmetic_load_store_flow": plan["resources"],
            "choices": [
                {
                    "groups": count,
                    "choice": choice.__dict__ | {"work": choice.work.__dict__, "setup": choice.setup.__dict__},
                }
                for chosen in plan["plan"]
                for choice, count in chosen.items()
            ],
            "replay": {},
        }
        for header in (7, 8):
            row["replay"][header] = replay(
                header, choices_for_group, args.cases, seeded_entries=entries, warm_levels=warm
            )
        report["profiles"][name] = row
    # Even granting temporary modification, the solver can choose the fixed minimum.
    unrestricted = select(boundary_pair(256))
    report["allowed_paid_setup_optimum"] = unrestricted["resources"]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
