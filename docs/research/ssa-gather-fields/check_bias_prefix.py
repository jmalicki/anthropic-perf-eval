"""Prove a read-only prefix substitution and physically replay both benchmark ABIs."""

import argparse
import json
import operator
from pathlib import Path
import random

import z3

from problem import SCRATCH_SIZE
import problem as local
from upstream.tests import frozen_problem as upstream
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from verification.kernel_dataflow import _execute


class WordSemantics:
    """Independent bit-vector operations with arbitrary initial memory words."""

    def __init__(self):
        self.mem = z3.Function("memory", z3.BitVecSort(32), z3.BitVecSort(32))

    def const(self, value):
        return z3.BitVecVal(value, 32)

    def binop(self, op, a, b):
        if op in ("==", "<"):
            return z3.If(a == b if op == "==" else z3.ULT(a, b), self.const(1), self.const(0))
        return {
            "+": operator.add,
            "-": operator.sub,
            "*": operator.mul,
            "&": operator.and_,
            "|": operator.or_,
            "^": operator.xor,
            "<<": operator.lshift,
            ">>": z3.LShR,
        }[op](a, b)

    def select(self, pred, yes, no):
        return z3.If(pred != 0, yes, no)

    def fma(self, a, b, c):
        return a * b + c


def summaries(bundles, terms):
    checked_ops({"instrs": bundles})
    scratch = [terms.const(0)] * SCRATCH_SIZE
    loads = []
    for bundle in bundles:
        pending = {}
        for engine, slots in bundle.items():
            for slot in slots:
                if engine == "store":
                    raise ValueError("cannot prove prefix with a memory write")
                if engine == "load" and slot[0] != "const":
                    off = slot[3] if slot[0] == "load_offset" else 0
                    loads.append((slot[0], scratch[slot[2] + off]))
                dst, out, _ = _execute(terms, scratch.__getitem__, engine, slot)
                if pending.keys() & set(dst):
                    raise ValueError("overlapping scratch writes")
                pending.update(zip(dst, out, strict=True))
        for word, value in pending.items():
            scratch[word] = value
    return loads, scratch


def prove(source, selected, stop):
    if not 0 < stop <= len(source):
        raise ValueError("prefix extent outside source tape")
    end = len(selected) - (len(source) - stop)
    if end < 0 or source[stop:] != selected[end:]:
        raise ValueError("unequal suffix")
    terms = WordSemantics()
    a, left = summaries(source[:stop], terms)
    b, right = summaries(selected[:end], terms)
    if [op for op, _ in a] != [op for op, _ in b]:
        raise ValueError("load order or width differs")
    pairs = list(zip(left, right, strict=True)) + [(x[1], y[1]) for x, y in zip(a, b, strict=True)]
    solver = z3.Solver()
    solver.add(z3.Or([x != y for x, y in pairs if not x.eq(y)]))
    verdict = solver.check()
    if verdict != z3.unsat:
        raise ValueError(f"prefix difference is {verdict}")
    return dict(z3=str(verdict), scratch_words=len(left), observed_loads=len(a), retained_suffix=len(source) - stop)


def run(abi, tape, memory):
    m = abi.Machine(memory[:], tape, debug_info=abi.DebugInfo(scratch_map={}), n_cores=1)
    m.enable_pause = m.enable_debug = False
    m.run()
    return m.mem, m.cycle


def replay(source, selected):
    result = []
    for abi in (upstream, local):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inp = abi.Input.generate(tree, 256, 16)
            tree.values[:] = [random.getrandbits(32) for _ in tree.values]
            inp.values[:] = [random.getrandbits(32) for _ in inp.values]
            memory = abi.build_mem_image(tree, inp)
            original, _ = run(abi, source, memory)
            actual, cycles = run(abi, selected, memory)
            reference = memory[:]
            for _ in abi.reference_kernel2(reference, {}):
                pass
            index, values = memory[5:7]
            if (
                actual != original
                or actual[:index] != memory[:index]
                or actual[values : values + 256] != reference[values : values + 256]
                or cycles != len(selected)
            ):
                raise ValueError("physical replay or protected frame mismatch")
            result.append(dict(header=memory[4], seed=seed, cycles=cycles))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("selected", type=Path)
    parser.add_argument("--stop", type=int, required=True)
    args = parser.parse_args()
    source, selected = (read_json(p) for p in (args.source, args.selected))
    print(
        json.dumps(
            dict(
                source=instruction_digest(source),
                selected=instruction_digest(selected),
                proof=prove(source, selected, args.stop),
                physical=replay(source, selected),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
