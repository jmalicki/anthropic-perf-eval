"""Full traversal control and a one-load D3 packet with eight selected field pairs."""

from argparse import ArgumentParser
from collections import Counter
import json
from pathlib import Path

from problem import HASH_STAGES, VLEN
from scripts.research.fixed_store_owner import address_bank, route_two_fields
from solver.count_bounds.replay import simulate_samples


def build(packed, slices=None, *, store_owner=False):
    """Keep ordinary tree indexing as an independent carrier through D5."""
    if store_owner and not packed:
        raise ValueError("the store owner needs the packed D3 record fields")
    code = []

    def issue(engine, *slot):
        code.append({engine: [list(slot)]})

    def immediate(dest, source, offset):
        issue("flow", "add_imm", dest, source, offset)

    def binary(name, dest, left, right):
        issue("valu", name, dest, left, right)

    scalar_zero, vector_zero = 850, 856
    issue("load", "vload", 0, scalar_zero)
    constants = {}
    for n in dict.fromkeys([1, 2, 3, 5, *[n for stage in HASH_STAGES for n in (stage[1], stage[4])]]):
        addr = 904 + VLEN * len(constants)
        issue("load", "const", 880, n)
        issue("valu", "vbroadcast", addr, 880)
        constants[n] = addr
    tree, indices, values = 4, 5, 6
    tree_vector = 80
    issue("valu", "vbroadcast", tree_vector, tree)

    def hashed(input_reg):
        for left, literal, merge, shift, amount in HASH_STAGES:
            binary(left, 160, input_reg, constants[literal])
            binary(shift, 168, input_reg, constants[amount])
            binary(merge, 144, 160, 168)
            input_reg = 144

    if packed:
        # All 40 D3 words precede the stride-three D5 table. The highest
        # D3 VLOAD overreads into that initialized table; only four fields
        # survive the load barrier, and the root is consumed immediately.
        for r in range(8):
            for field, node in ((0, 15 + 2 * r), (1, 16 + 2 * r), (4, 7 + r)):
                immediate(881, tree, node)
                issue("load", "load", 882, 881)
                immediate(883, indices, 5 * r + field)
                issue("store", "store", 883, 882)
            for branch in (0, 1):
                immediate(882, indices, 40 + 3 * (4 * r + 2 * branch))
                immediate(883, indices, 5 * r + 2 + branch)
                issue("store", "store", 883, 882)
        for r in range(32):
            immediate(881, tree, 31 + r)
            issue("load", "load", 882, 881)
            immediate(883, indices, 40 + 3 * r)
            issue("store", "store", 883, 882)
        immediate(880, indices, -35)
        issue("valu", "vbroadcast", 88, 880)
        if store_owner:
            code.extend(address_bank(512, indices, constants[1], 136))

    for group in range(32):
        immediate(885, values, group * VLEN)
        issue("load", "vload", 144, 885)
        binary("+", 128, vector_zero, vector_zero)
        for r in range(16):
            if r == 3:
                start = len(code)
            if packed and r == 3:
                issue("valu", "multiply_add", 120, 128, constants[5], 88)
                for pair in range(4):
                    for lane in (pair, pair + 4):
                        physical = 400 + 8 * pair + 4 * (lane // 4)
                        issue("load", "vload", physical, 120 + lane)
                        issue("alu", "^", 152 + lane, 144 + lane, physical + 4)
            elif store_owner and r == 4:
                loaded_rows = [400 + 8 * (lane % 4) + 4 * (lane // 4) for lane in range(VLEN)]
                children = [(row, row + 1) for row in loaded_rows]
                pointers = [(row + 2, row + 3) for row in loaded_rows]
                code.extend(route_two_fields((children, pointers), 136, 512, 536, (552, 176)))
                binary("^", 152, 144, 552)
            elif packed and r == 4:
                for pair in range(4):
                    base = 400 + 8 * pair - pair
                    issue("flow", "vselect", 448 + 8 * pair, 136, base + 1, base)
                    issue("flow", "vselect", 480 + 8 * pair, 136, base + 3, base + 2)
                    for lane in (pair, pair + 4):
                        issue("alu", "^", 152 + lane, 144 + lane, 448 + 8 * pair + lane)
                        issue("alu", "+", 176 + lane, 480 + 8 * pair + lane, scalar_zero)
            else:
                if packed and r == 5:
                    issue("valu", "multiply_add", 120, 136, constants[3], 176)
                else:
                    binary("+", 120, 128, tree_vector)
                for lane in range(VLEN):
                    issue("load", "load", 112 + lane, 120 + lane)
                binary("^", 152, 144, 112)
            hashed(152)
            binary("&", 136, 144, constants[1])
            if r == 10:
                binary("+", 128, vector_zero, vector_zero)
            else:
                issue("valu", "multiply_add", 128, 128, constants[2], constants[1])
                binary("+", 128, 128, 136)
            if slices is not None and r == 5:
                slices.append((start, len(code)))
        issue("store", "vstore", 885, 144)
        binary("+", 560 + group * VLEN, 128, vector_zero)
    for group in range(32):
        immediate(884, indices, group * VLEN)
        issue("store", "vstore", 884, 560 + group * VLEN)
    return {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--control", action="store_true")
    parser.add_argument("--store-owner", action="store_true")
    args = parser.parse_args()
    if args.store_owner and args.control:
        parser.error("--store-owner requires the packed treatment")
    tape = build(not args.control, store_owner=args.store_owner)
    if args.out:
        with args.out.open("x") as f:
            json.dump(tape, f, separators=(",", ":"))
    count = Counter(e for b in tape["instrs"] for e, ss in b.items() for _ in ss)
    print(json.dumps({"issues": count, "replay": simulate_samples(tape, seeds=(123, 9241))}, indent=2))


if __name__ == "__main__":
    main()
