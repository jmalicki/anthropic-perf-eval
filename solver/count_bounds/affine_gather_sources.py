"""Find finite families of addresses between two lane-wise packet gathers in SSA."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import product
import json
from pathlib import Path

MASK = (1 << 32) - 1


class OutsideGrammar(Exception):
    """The producer did not establish a table identity in this grammar."""


def register(src):
    return src["VReg"]["id"], src["VReg"]["width"]


def destination(op):
    if not op.get("dest"):
        return None
    index, width = op["dest"][1:].split("_")
    return int(index), {"s": "scalar", "v": "vector"}[width]


@dataclass(frozen=True)
class Affine:
    offset: int = 0
    terms: tuple = ()

    @classmethod
    def symbol(cls, name):
        return cls(0, ((name, 1),))

    def scaled(self, n):
        return Affine(self.offset * n & MASK, tuple((k, (n * v) & MASK) for k, v in self.terms if n * v & MASK))

    def plus(self, other):
        terms = Counter(dict(self.terms))
        terms.update(dict(other.terms))
        return Affine(
            (self.offset + other.offset) & MASK, tuple(sorted((k, v & MASK) for k, v in terms.items() if v & MASK))
        )

    def times(self, other):
        if not self.terms:
            return other.scaled(self.offset)
        if not other.terms:
            return self.scaled(other.offset)
        raise OutsideGrammar()


def check_shape(op):
    """Validate operands of every instruction whose semantics the finder interprets."""
    code, engine, srcs = op["opcode"], op["engine"], op["srcs"]
    out = destination(op)
    if code in ("const", "const_choice"):
        widths = ["imm"] if engine == "load" and out and out[1] == "scalar" else []
    elif code in ("vbroadcast", "vload"):
        expected = "valu" if code == "vbroadcast" else "load"
        widths = ["scalar"] if engine == expected and out and out[1] == "vector" else []
    elif code == "add_imm":
        widths = ["scalar", "imm"] if engine == "flow" and out and out[1] == "scalar" else []
    elif code == "vselect":
        widths = ["vector"] * 3 if engine == "flow" and out and out[1] == "vector" else []
    elif code == "multiply_add":
        widths = ["vector"] * 3 if engine == "valu" and out and out[1] == "vector" else []
    elif (
        code == "=="
        and engine == "valu"
        and out
        and out[1] == "vector"
        and len(srcs) == 2
        and srcs[0] == srcs[1]
        and "VReg" in srcs[0]
    ):
        # The stock constant-one idiom uses the same physical lane range twice,
        # including when it starts at the scalar zero register.
        widths = [register(srcs[0])[1]] * 2
    elif code in ("+", "-", "*", "<<", ">>", "&", "|", "^", "<", "=="):
        width = {"alu": "scalar", "valu": "vector"}.get(engine)
        widths = [width] * 2 if width and out and out[1] == width else []
    else:
        return
    actual = ["imm" if "Imm" in arg else register(arg)[1] for arg in srcs]
    if not widths or actual != widths:
        raise ValueError(f"invalid {engine}/{code} operands on SSA op {op['id']}")


class Index:
    def __init__(self, ssa):
        self.ops = ssa["ssa_ops"]
        self.defs = {}
        self.owners = {}
        for i, op in enumerate(self.ops):
            check_shape(op)
            out = destination(op)
            if out:
                if out in self.defs:
                    raise ValueError("multiple definitions of SSA register")
                self.defs[out] = i
        for key, lanes in ssa["vector_group_lanes"].items():
            if len(lanes) != 8:
                continue
            for lane, r in enumerate(lanes):
                if r in self.owners:
                    raise ValueError("ambiguous vector lane")
                self.owners[r] = ((int(key), "vector"), lane)
        for r, (owner, _) in self.owners.items():
            if owner in self.defs and (r, "scalar") in self.defs:
                raise ValueError("ambiguous independent vector and scalar definitions")
        for i, op in enumerate(self.ops):
            for src in op["srcs"]:
                if "VReg" not in src:
                    continue
                operand = register(src)
                if operand not in self.defs and operand[1] == "scalar" and operand[0] in self.owners:
                    operand = self.owners[operand[0]][0]
                if self.defs.get(operand, -1) >= i:
                    raise ValueError("SSA operand used before its definition")
        reads = defaultdict(lambda: defaultdict(list))
        for i, op in enumerate(self.ops):
            if (op["engine"], op["opcode"]) != ("load", "vload") or len(op["srcs"]) != 1:
                continue
            arg = register(op["srcs"][0])
            if arg in self.defs or arg[1] != "scalar" or arg[0] not in self.owners:
                continue
            vector, lane = self.owners[arg[0]]
            if vector in self.defs and self.defs[vector] < i:
                reads[vector][lane].append(i)
        self.gathers = {
            v: tuple(lanes[j][0] for j in range(8))
            for v, lanes in reads.items()
            if len(lanes) == 8 and all(len(lst) == 1 for lst in lanes.values())
        }

    def op(self, r):
        return self.ops[self.defs[r]]

    @lru_cache(None)
    def constant(self, r):
        """Uniform constant, or None when this analysis cannot establish one."""
        if r not in self.defs:
            return None
        op = self.op(r)
        srcs = op["srcs"]
        code = op["opcode"]
        if code in ("const", "const_choice") and op["engine"] == "load":
            return srcs[0]["Imm"] & MASK
        if code == "==" and len(srcs) == 2 and srcs[0] == srcs[1]:
            return 1
        if code not in ("vbroadcast", "+", "-", "*", "<<", ">>", "&", "|", "^", "multiply_add", "add_imm"):
            return None
        args = [s["Imm"] & MASK if "Imm" in s else self.constant(register(s)) for s in srcs]
        if None in args:
            return None
        a = args[0]
        if code == "vbroadcast":
            return a
        b = args[1]
        if code == "multiply_add":
            return (a * b + args[2]) & MASK
        if code == "<<":
            return (a << b) & MASK if b < 32 else 0
        if code == ">>":
            return a >> b if b < 32 else 0
        return {"+": a + b, "add_imm": a + b, "-": a - b, "*": a * b, "&": a & b, "|": a | b, "^": a ^ b}[code] & MASK

    def bit(self, r):
        if r not in self.defs or self.constant(r) is not None:
            return False
        op = self.op(r)
        return op["opcode"] in ("<", "==") or (
            op["opcode"] == "&" and any(self.constant(register(x)) == 1 for x in op["srcs"])
        )

    def leaves(self, target):
        """Stop at preceding gathers, broadcast scalar inputs and proven Boolean values."""
        parents, bits = set(), set()
        todo = [target]
        visited = set()
        while todo:
            r = todo.pop()
            if r in visited:
                continue
            visited.add(r)
            if r != target and r in self.gathers:
                parents.add(r)
            elif r[1] == "scalar" or self.constant(r) is not None:
                continue
            elif self.bit(r):
                bits.add(r)
            elif r not in self.defs:
                raise OutsideGrammar()
            else:
                op = self.op(r)
                if op["opcode"] not in ("vbroadcast", "+", "-", "*", "<<", "multiply_add", "vselect"):
                    raise OutsideGrammar()
                todo.extend(register(a) for a in op["srcs"] if "VReg" in a)
        return parents, sorted(bits, key=lambda r: self.defs[r])

    def arm(self, target, parent, assignment):
        @lru_cache(None)
        def evaluate(r):
            if r == parent:
                return Affine.symbol("previous_address")
            if r in assignment:
                return Affine(assignment[r])
            c = self.constant(r)
            if c is not None:
                return Affine(c)
            if r not in self.defs:
                if r[1] == "scalar":
                    return Affine.symbol(f"s{r[0]}")
                raise OutsideGrammar()
            op = self.op(r)
            code = op["opcode"]
            supported = ("vbroadcast", "vselect", "+", "add_imm", "-", "*", "multiply_add", "<<")
            if code not in supported:
                if r[1] == "scalar":
                    return Affine.symbol(f"s{r[0]}")
                raise OutsideGrammar()

            def arg(i):
                source = op["srcs"][i]
                return Affine(source["Imm"] & MASK) if "Imm" in source else evaluate(register(source))

            if code == "vbroadcast":
                return arg(0)
            if code == "vselect":
                pred = arg(0)
                if pred.terms:
                    raise OutsideGrammar()
                return arg(1 if pred.offset else 2)
            a, b = arg(0), arg(1)
            if code in ("+", "add_imm"):
                return a.plus(b)
            if code == "-":
                return a.plus(b.scaled(-1))
            if code == "<<":
                if b.terms:
                    raise OutsideGrammar()
                return a.scaled(1 << b.offset if b.offset < 32 else 0)
            ab = a.times(b)
            return ab.plus(arg(2)) if code == "multiply_add" else ab

        return evaluate(target)


def families(index, max_bits=2):
    for target, load_sites in index.gathers.items():
        try:
            parents, bits = index.leaves(target)
            if len(parents) != 1 or len(bits) > max_bits:
                continue
            parent = parents.pop()
            sources = index.gathers[parent]
            if any(prior >= later for prior, later in zip(sources, load_sites, strict=True)):
                continue
            rows = [
                index.arm(target, parent, dict(zip(bits, values, strict=True)))
                for values in product(range(2), repeat=len(bits))
            ]
            if not all("previous_address" in dict(row.terms) for row in rows):
                continue
            if any(row.terms != rows[0].terms for row in rows):
                continue
            yield parent, target, bits, rows
        except OutsideGrammar:
            continue


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("schedule", type=Path)
    args = p.parse_args()
    index = Index(json.loads(args.schedule.read_bytes()))
    for parent, target, bits, rows in families(index):
        print(
            json.dumps(
                dict(
                    parent=parent[0],
                    target=target[0],
                    bits=[r[0] for r in bits],
                    terms=rows[0].terms,
                    offsets=[r.offset for r in rows],
                )
            )
        )


if __name__ == "__main__":
    main()
