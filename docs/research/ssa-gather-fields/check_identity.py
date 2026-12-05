"""Check every discovered finite address family against the source expression in Z3."""

import argparse
from collections import Counter
from functools import lru_cache
from itertools import product
import json
from pathlib import Path

import z3

if __package__:
    from .discover import Index, families, register
else:
    from discover import Index, families, register


def verify(index, parent, target, bits, rows):
    word = lambda n: z3.BitVecVal(n, 32)
    names = {"previous_address": z3.BitVec("earlier_address", 32)}
    flags = {reg: z3.Bool(f"flag{k}") for k, reg in enumerate(bits)}

    @lru_cache(None)
    def expr(reg):
        if reg == parent:
            return names["previous_address"]
        if reg in flags:
            return z3.If(flags[reg], word(1), word(0))
        op = index.op(reg) if reg in index.defs else {}
        code = op.get("opcode")

        def arg(i):
            src = op["srcs"][i]
            return word(src["Imm"]) if "Imm" in src else expr(register(src))

        if code in ("const", "const_choice", "vbroadcast"):
            return arg(0)
        if code in ("vselect", "select"):
            return z3.If(arg(0) != 0, arg(1), arg(2))
        if code == "multiply_add":
            return arg(0) * arg(1) + arg(2)
        if code in ("+", "add_imm"):
            return arg(0) + arg(1)
        if code == "-":
            return arg(0) - arg(1)
        if code == "*":
            return arg(0) * arg(1)
        if code == "<<":
            return arg(0) << arg(1)
        if code == ">>":
            return z3.LShR(arg(0), arg(1))
        if code == "&":
            return arg(0) & arg(1)
        if code == "|":
            return arg(0) | arg(1)
        if code == "^":
            return arg(0) ^ arg(1)
        if code in ("==", "<"):
            if op["srcs"][0] == op["srcs"][1]:
                return word(int(code == "=="))
            cmp = arg(0) == arg(1) if code == "==" else z3.ULT(arg(0), arg(1))
            return z3.If(cmp, word(1), word(0))
        if reg[1] != "scalar":
            raise ValueError("unaccounted vector input")
        name = f"s{reg[0]}"
        names[name] = z3.BitVec(name, 32)
        return names[name]

    source = expr(target)
    expressions = []
    for row in rows:
        value = word(row.offset)
        for name, coefficient in row.terms:
            if name not in names:
                # A uniform scalar subexpression may have been left symbolic by the
                # affine finder. Use its actual SSA meaning in the independent proof.
                if not name.startswith("s"):
                    raise ValueError("unbound affine term")
                names[name] = expr((int(name[1:]), "scalar"))
            value += names[name] * word(coefficient)
        expressions.append(value)
    for choices, expected in zip(product((False, True), repeat=len(bits)), expressions, strict=True):
        bindings = [(flags[r], z3.BoolVal(value)) for r, value in zip(bits, choices, strict=True)]
        branch = z3.substitute(source, *bindings)
        difference = z3.simplify(branch - expected, som=True, sort_sums=True)
        solver = z3.SolverFor("QF_BV")
        solver.set(rlimit=200000)
        solver.add(difference != 0)
        status = solver.check()
        if status != z3.unsat:
            raise ValueError(f"unverified {target} at {choices}: {status}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("schedule", type=Path)
    a = p.parse_args()
    index = Index(json.loads(a.schedule.read_bytes()))
    counts = Counter()
    for parent, target, bits, rows in families(index):
        verify(index, parent, target, bits, rows)
        counts[len(rows)] += 1
    print(json.dumps(dict(z3=z3.get_version_string(), verified_by_case_count=counts)))


if __name__ == "__main__":
    main()
