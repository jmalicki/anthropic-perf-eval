"""Emit an independently executable full traversal with the three-visit packed layout."""

from collections import Counter

from layout import gates, key, payloads, physical_blocks, synthesize
from problem import HASH_STAGES
from solver.count_bounds.replay import simulate_samples


def build(roots):
    code = []

    def issue(engine, *slot):
        code.append({engine: [list(slot)]})

    def offset(dest, src, delta):
        issue("flow", "add_imm", dest, src, delta)

    def op(name, dest, *args):
        issue("valu", name, dest, *args)

    def select(dest, bit, high, low):
        issue("flow", "vselect", dest, bit, high, low)

    constants = {}

    def const(value):
        if value not in constants:
            reg = 544 + 8 * len(constants)
            assert reg < 816
            issue("load", "const", 10, value & 0xFFFFFFFF)
            op("vbroadcast", reg, 10)
            constants[value] = reg
        return constants[value]

    issue("load", "vload", 0, 9)
    for group in range(32):
        offset(11, 6, 8 * group)
        issue("load", "vload", 24 + 8 * group, 11)
    blocks = physical_blocks()
    for block, fields in zip(blocks, payloads()):
        for field, node in enumerate(fields):
            depth = (node + 1).bit_length() - 1
            real_node = key(depth, (1 << depth) - 1 - (node - key(depth, 0)))
            offset(11, 4, real_node)
            issue("load", "load", 12, 11)
            offset(13, 5, 8 * block + field)
            issue("store", "store", 13, 12)
    for i, k in enumerate([0, 1, 2, *range(3, 7)]):
        offset(11, 5, 8 * blocks[k])
        op("vbroadcast", 1360 + 8 * i, 11)

    tree, bound = 1416, 1424
    op("vbroadcast", tree, 4)
    offset(11, 4, 1022)
    op("vbroadcast", bound, 11)
    p2, p3, q5, p5, carrier = 1432, 1440, 1448, 1456, 1464
    x, y, idx, addr, val, nodes, temp, temp2 = range(1472, 1536, 8)
    bits = [1288 + 8 * i for i in range(9)]

    def fetch(visit, pointer):
        for lane in range(8):
            issue("load", "vload", x, pointer + lane)
            for field in range(8):
                issue("alu", "+", 816 + 64 * visit + 8 * field + lane, x + field, 9)

    def read(root):
        seen = {}

        def emit(expr):
            if len(expr) == 2:
                visit, field = expr
                return 816 + 64 * visit + 8 * field
            if expr not in seen:
                bit, low, high = expr
                left, right = emit(low), emit(high)
                reg = 1008 + 8 * len(seen)
                assert reg < 1288
                select(reg, bits[bit], right, left)
                seen[expr] = reg
            return seen[expr]

        return emit(root)

    for group in range(32):
        op("+", val, 24 + 8 * group, const(0))
        op("+", idx, const(0), const(0))
        for depth in range(16):
            if depth == 3:
                select(x, bits[1], 1392, 1384)
                select(y, bits[1], 1408, 1400)
                select(p2, bits[0], y, x)
                op("-", temp, bits[2], const(2))
                op("multiply_add", p3, temp, const(56), p2)
                fetch(0, p3)
            elif depth == 5:
                select(x, bits[3], const(48), const(24))
                op("+", q5, p3, x)
                op("-", temp, bits[4], const(2))
                op("multiply_add", p5, temp, const(8), q5)
                fetch(1, p5)
            elif depth == 7:
                select(x, bits[0], 1376, 1368)
                select(y, bits[4], 1360, x)
                select(x, bits[3], y, p2)
                select(carrier, bits[5], x, q5)
                fetch(2, carrier)
            if 3 <= depth <= 8:
                source = read(roots[depth - 3])
            else:
                if depth == 9:
                    rank = bits[0]
                    for bit in bits[1:]:
                        op("multiply_add", idx, rank, const(2), bit)
                        rank = idx
                    op("-", addr, bound, idx)
                    op("-", idx, const(1022), idx)
                else:
                    op("+", addr, idx, tree)
                for lane in range(8):
                    issue("load", "load", nodes + lane, addr + lane)
                source = nodes
            op("^", val, val, source)
            for left, literal, merge, shift, amount in HASH_STAGES:
                op(left, temp, val, const(literal))
                op(shift, temp2, val, const(amount))
                op(merge, val, temp, temp2)
            op("&", y, val, const(1))
            if depth < 9:
                op("^", bits[depth], y, const(1))
            if depth == 10:
                op("+", idx, const(0), const(0))
            elif depth < 2 or depth >= 9:
                op("multiply_add", idx, idx, const(2), const(1))
                op("+", idx, idx, y)
        op("+", 24 + 8 * group, val, const(0))
        op("+", 280 + 8 * group, idx, const(0))
    for group in range(32):
        for header, result in [(5, 280), (6, 24)]:
            offset(11, header, 8 * group)
            issue("store", "vstore", 11, result + 8 * group)
    return {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}


if __name__ == "__main__":
    roots = synthesize()
    print("Mux gates by depth", [len(gates(tree)) for tree in roots])
    print("Shared mux gates", len(set().union(*(gates(tree) for tree in roots))))
    tape = build(roots)
    print("Engine issues", Counter(e for bundle in tape["instrs"] for e in bundle))
    receipt = simulate_samples(tape, seeds=(123, 9241))
    print(receipt)
