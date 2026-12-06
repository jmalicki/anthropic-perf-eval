"""Match dynamic machine operand tuples against the reference hash on a frozen input."""

from collections import Counter, defaultdict
import argparse
import json
from pathlib import Path
import random

from upstream.tests import frozen_problem as fp


MASK = (1 << 32) - 1
C0, C1, C2, C3, C4, C5 = [s[1] for s in fp.HASH_STAGES]


def key(op, *args):
    if op in ("^", "&", "|", "+", "multiply_add"):
        a, b, *more = args
        return (op, min(a, b), max(a, b), *more)
    return (op, *args)


def signatures(tree, inputs):
    signatures = defaultdict(list)
    indices = list(inputs.indices)
    values = list(inputs.values)
    for r in range(inputs.rounds):
        for lane, (idx, val) in enumerate(zip(indices, values)):
            node = tree.values[idx]
            x = val ^ node
            a = (4097 * x + C0) & MASK
            s = a >> 19
            b = a ^ s ^ C1
            l = (33 * b + C2 + C3) & MASK
            t = (16896 * b + (C2 << 9)) & MASK
            j = l ^ t
            e = (9 * j + C4) & MASK
            end = e >> 16
            h = e ^ end ^ C5
            patterns = {
                "head FMA": key("multiply_add", x, 4097, C0),
                "head shift": key(">>", a, 19),
                "head XOR C1 into a": key("^", a, C1),
                "head XOR C1 into shift": key("^", s, C1),
                "head XOR a with shift": key("^", a, s),
                "head join after a^C1": key("^", a ^ C1, s),
                "head join after shift^C1": key("^", a, s ^ C1),
                "head join after a^shift": key("^", a ^ s, C1),
                "merged FMA 33": key("multiply_add", b, 33, (C2 + C3) & MASK),
                "merged FMA 16896": key("multiply_add", b, 16896, (C2 << 9) & MASK),
                "merged XOR": key("^", l, t),
                "tail FMA": key("multiply_add", j, 9, C4),
                "tail shift": key(">>", e, 16),
                "tail lazy XOR": key("^", e, end),
                "tail C5 into e": key("^", e, C5),
                "tail C5 into shift": key("^", end, C5),
                "tail true from e^C5": key("^", e ^ C5, end),
                "tail true from shift^C5": key("^", e, end ^ C5),
                "tail restore lazy": key("^", e ^ end, C5),
                "branch lazy bit": key("&", e ^ end, 1),
                "branch true bit": key("&", h, 1),
                "branch negative offset": key("|", e ^ end, MASK - 1),
                "node true and raw": key("^", val, node),
                "node lazy and encoded": key("^", val ^ C5, node ^ C5),
                "node lazy and raw": key("^", val ^ C5, node),
                "node repair": key("^", x ^ C5, C5),
                "early legacy FMA": key("multiply_add", j, 65545, (C4 + 65536) & MASK),
                "early normalized FMA": key("multiply_add", j, 0x80048000, 0xA3628000),
                "early masked AND": key("&", (65545 * j + C4) & MASK, 65536),
                "early masked FMA": key("multiply_add", j, 65545, C4),
            }
            for label, sig in patterns.items():
                signatures[sig].append((label, r, lane))
            assert h == fp.myhash(x)
            indices[lane] = 2 * idx + 1 + (h & 1)
            if indices[lane] >= len(tree.values):
                indices[lane] = 0
            values[lane] = h
    return signatures, values


def trace(kernel, seed):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    expected, output = signatures(tree, inputs)
    seen = defaultdict(set)
    placement = defaultdict(Counter)
    issued = Counter()
    overlaps = Counter()

    def observe(op, args, engine):
        matches = expected.get(key(op, *args), ())
        labels = {label for label, _, _ in matches}
        if len(labels) > 1:
            overlaps[tuple(sorted(labels))] += 1
        for label in labels:
            placement[label][engine] += 1
        for label, r, lane in matches:
            seen[label].add((r, lane))

    class Machine(fp.Machine):
        engine = "alu"

        def step(self, instr, core):
            for engine, slots in instr.items():
                issued[engine] += len(slots)
            super().step(instr, core)

        def valu(self, core, *slot):
            self.engine = "valu"
            if slot[0] == "multiply_add":
                _, _, *args = slot
                for i in range(fp.VLEN):
                    observe("multiply_add", [core.scratch[v + i] for v in args], "valu")
            super().valu(core, *slot)
            self.engine = "alu"

        def alu(self, core, op, dest, a, b):
            observe(op, [core.scratch[a], core.scratch[b]], self.engine)
            super().alu(core, op, dest, a, b)

    machine = Machine(mem, kernel, fp.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    assert machine.mem[mem[6] : mem[6] + 256] == output
    return machine.cycle, seen, placement, dict(issued), overlaps


def profile(path):
    kernel = json.loads(path.read_text())["instrs"]
    return profile_instructions(kernel)


def profile_instructions(kernel):
    cycles, first, placement, issued, overlaps = trace(kernel, 123)
    other_cycles, second, other_placement, other_issued, other_overlaps = trace(kernel, 9241)
    assert cycles == other_cycles
    rows = {}
    for label in sorted(first.keys() | second.keys()):
        hits = first[label] & second[label]
        if hits:
            rounds = Counter(r for r, _ in hits)
            rows[label] = {
                "distinct_lane_rounds_both_seeds": len(hits),
                "by_round": [rounds[r] for r in range(16)],
                "alu_lanes_per_seed": [placement[label]["alu"], other_placement[label]["alu"]],
                "valu_lanes_per_seed": [placement[label]["valu"], other_placement[label]["valu"]],
            }
    categories = Counter()
    for label, row in rows.items():
        for scalar, vector in zip(row["alu_lanes_per_seed"], row["valu_lanes_per_seed"]):
            if scalar + vector != row["distinct_lane_rounds_both_seeds"]:
                raise ValueError(f"ambiguous or seed-dependent lane count for {label}")
        if label.startswith("node "):
            category = "node xor"
        elif label.startswith(("early ", "branch ")):
            category = "branch and early producer"
        else:
            category = "hash and repair"
        categories[category] += row["distinct_lane_rounds_both_seeds"]
    for labels in overlaps.keys() | other_overlaps.keys():
        if len(set(labels) & rows.keys()) > 1:
            raise ValueError(f"physical operation assigned multiple categories: {labels}")
    total = issued["alu"] + fp.VLEN * issued["valu"]
    assert total == other_issued["alu"] + fp.VLEN * other_issued["valu"]
    categories["remainder"] = total - sum(categories.values())
    return {
        "cycles": cycles,
        "seeds": [123, 9241],
        "issued_slots_per_seed": [issued, other_issued],
        "arithmetic_lanes": dict(categories),
        "matches": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps([profile(path) for path in args.kernel], indent=2))
