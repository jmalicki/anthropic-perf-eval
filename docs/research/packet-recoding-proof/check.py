"""Check the normalizer on bit-vectors and the capacity cuts on small calendars."""

from collections import Counter
from itertools import product

from ortools.sat.python import cp_model
import z3

from semantic_floor import LaneTerms, floor, strongest_windows


def check_normalization():
    g = LaneTerms()
    x, y = z3.BitVecs("x y", 32)
    ix, iy = [g.term("input", (), label) for label in ("x", "y")]
    expr = {ix: x, iy: y}
    atoms = [ix, iy, *(g.literal(c) for c in (0, 1, 3, 32, -1))]

    def tree(i):
        if i not in expr:
            name, args = g.nodes[i]
            expr[i] = z3.BitVecVal(g.constants[i], 32) if name == "constant" else apply(name, [tree(a) for a in args])
        return expr[i]

    def apply(op, args):
        a, b = args[:2]
        if op == "multiply_add":
            return a * b + args[2]
        if op == "select":
            return z3.If(a != 0, b, args[2])
        return {
            "+": lambda: a + b,
            "-": lambda: a - b,
            "*": lambda: a * b,
            "&": lambda: a & b,
            "|": lambda: a | b,
            "^": lambda: a ^ b,
            "<<": lambda: a << b,
            ">>": lambda: z3.LShR(a, b),
            "==": lambda: z3.If(a == b, z3.BitVecVal(1, 32), z3.BitVecVal(0, 32)),
        }[op]()

    assertions = []
    nested = g.arithmetic("+", (ix, g.literal(4)))
    for op in ("+", "-", "*", "&", "|", "^", "<<", ">>", "==", "multiply_add", "select"):
        for args in product([*atoms, nested], repeat=3 if op in ("multiply_add", "select") else 2):
            out = g.select(*args) if op == "select" else g.arithmetic(op, args)
            assertions.append(tree(out) != apply(op, [tree(a) for a in args]))
    solver = z3.Solver()
    solver.add(z3.Or(*assertions))
    if solver.check() != z3.unsat:
        raise ValueError("word normalization mismatch")
    return len(assertions)


def check_windows():
    # The CP model picks each term's issue clock and engine separately. A FLOW
    # add consumes a full slot; selects may use any of eight independent lanes.
    jobs = [(0, 1, "select")] * 3 + [(1, 1, "add_immediate")] * 3 + [(1, 2, "arithmetic")] * 3 + [(2, 0, "select")] * 4
    capacities = {"arithmetic": 1, "flow": 1}
    cuts = strongest_windows(Counter(jobs), capacities)
    last = 8
    m = cp_model.CpModel()
    end = m.new_int_var(1, last, "makespan")
    arithmetic = [[] for _ in range(last)]
    flow = [[] for _ in range(last)]
    for j, (head, tail, kind) in enumerate(jobs):
        choices = []
        for tick in range(head, last - tail):
            for engine in ("flow", "alu") if kind == "add_immediate" else ("flow",) if kind == "select" else ("alu",):
                used = m.new_bool_var(f"j{j}_{engine}_{tick}")
                m.add(end >= tick + 1 + tail).only_enforce_if(used)
                if engine == "alu":
                    arithmetic[tick].append(used)
                else:
                    flow[tick].append(used * (1 if kind == "select" else 8))
                choices.append(used)
        m.add_exactly_one(choices)
    for alu_rows, flow_rows in zip(arithmetic, flow, strict=True):
        m.add(sum(alu_rows) <= 1)
        m.add(sum(flow_rows) <= 8)
    m.minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1.0
    if solver.solve(m) != cp_model.OPTIMAL:
        raise ValueError("tiny calendar failed to close")
    bound = max(r["lower_bound"] for r in cuts.values())
    if bound != solver.value(end):
        raise ValueError((cuts, solver.value(end)))
    return bound, solver.response_proto.deterministic_time


def check_lift():
    # The XOR reads the preceding value even as a coissued load replaces that word.
    # The two equal differences, both stored, merge. The extra product is dead.
    code = [
        {"load": [["load", 1, 0], ["load", 2, 0]]},
        {"alu": [["^", 3, 1, 2], ["^", 4, 2, 1], ["*", 5, 1, 2]], "load": [["load", 1, 0]]},
        {"store": [["store", 0, 3], ["store", 0, 4]]},
    ]
    receipt = floor(code, 3)
    if receipt["operators"] != {"^": 1} or receipt["lower_bound"] != 3:
        raise ValueError(receipt)
    return receipt["lower_bound"]


if __name__ == "__main__":
    print("Word equivalences proved:", check_normalization())
    print("Read-before-write and liveness:", check_lift())
    print("Window bound, exact CP-SAT optimum and consumed deterministic work:", check_windows())
