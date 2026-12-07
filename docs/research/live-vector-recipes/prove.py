"""Prove candidate recipes by checking all eight output lanes in a cut bit-vector model."""

import argparse
from functools import cache
from collections import Counter
import json
from pathlib import Path

import z3


def prove(sched, data):
    definitions = {int(op["dest"].split("_")[0][1:]): op for op in reversed(sched["ssa_ops"]) if op["dest"]}
    group = {int(k): v for k, v in sched["vector_group_lanes"].items()}
    lane_of = {lane: (g, i) for g, lanes in group.items() if g in definitions for i, lane in enumerate(lanes)}

    def word(k):
        return z3.BitVecVal(k, 32)

    def apply(op, a, b=None, c=None):
        return {
            "+": lambda: a + b,
            "add_imm": lambda: a + b,
            "-": lambda: a - b,
            "*": lambda: a * b,
            "^": lambda: a ^ b,
            "&": lambda: a & b,
            "|": lambda: a | b,
            ">>": lambda: z3.LShR(a, b),
            "<<": lambda: a << b,
            "<": lambda: z3.If(z3.ULT(a, b), word(1), word(0)),
            "==": lambda: z3.If(a == b, word(1), word(0)),
            "multiply_add": lambda: a * b + c,
            "vselect": lambda: z3.If(a != 0, b, c),
            "select_choice": lambda: z3.If(a != 0, b, c),
            "select": lambda: z3.If(a != 0, b, c),
            "alias": lambda: a,
        }[op]()

    def is_vector(v):
        return v in group and v not in definitions or v in definitions and definitions[v]["dest"].endswith("_v")

    @cache
    def value(v, lane, depth):
        if v == 0:
            return word(0)
        if not is_vector(v):
            lane = 0
        if v in lane_of:
            g, i = lane_of[v]
            return value(g, i, depth)

        def unknown():
            return z3.BitVec(f"v{v}_{lane}", 32)

        if v not in definitions:
            if v in group:
                return value(group[v][lane], 0, depth)
            return unknown()
        op = definitions[v]
        kind = op["opcode"]
        if kind in ("const", "const_choice"):
            return word(op["srcs"][0]["Imm"])
        if kind in ("load", "vload", "demanded_packet_select") or not depth:
            return unknown()

        def src(row):
            if "Imm" in row:
                return word(row["Imm"])
            return value(row["VReg"]["id"], lane, depth - 1)

        args = [src(r) for r in op["srcs"]]
        if kind == "vbroadcast":
            return args[0]
        return z3.simplify(apply(kind, *args))

    results = []
    for row in data["cases"]:
        target = row["target"]
        for opcode, args, gone in row["recipes"]:
            attempts = []
            for depth in (3, 6, 10):
                solver = z3.Solver()
                solver.set(rlimit=50000)
                solver.add(
                    z3.Or(
                        *(
                            value(target, k, depth) != z3.simplify(apply(opcode, *(value(v, k, depth) for v in args)))
                            for k in range(8)
                        )
                    )
                )
                status = str(solver.check())
                attempts.append((depth, status))
                if status == "unsat":
                    break
            results.append(dict(target=target, opcode=opcode, args=args, gone=gone, attempts=attempts, status=status))
            print(target, opcode, args, status, attempts, flush=True)
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("ssa", "catalog", "out"):
        p.add_argument(arg, type=Path)
    args = p.parse_args()
    results = prove(json.loads(args.ssa.read_text()), json.loads(args.catalog.read_text()))
    args.out.write_text(json.dumps(results, indent=2) + "\n")
    print(Counter(row["status"] for row in results), flush=True)
