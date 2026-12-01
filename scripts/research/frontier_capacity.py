"""Certify upper bounds on work issued in the first/last k cycles of a RAW DAG.

Read a graph saved by python -m scripts.kernel_lift.  Times in the capture
are used only for topological ordering. No operation has a pinned start.
"""

import argparse
import json
from itertools import groupby

from ortools.linear_solver import pywraplp


# Arithmetic counts are integral eighths of a vector equivalent.
ARITH = {"alu": 1, "valu": 8}
CAPACITY = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
SCALE = 1_000_000


def upper_bound(engines, parents, order, width, pooled, objective, relaxed=()):
    """A certified integer upper bound on issued work for the chosen direction."""
    heights = [0] * len(engines)
    for i in order:
        heights[i] = max((heights[p] + 1 for p in parents[i]), default=0)
    # Only objective-bearing nodes can improve the maximum. Keep their
    # prerequisite cones; all other nodes can be omitted in this window.
    needed = {i for i in order if heights[i] < width and objective.get(engines[i], 0)}
    for i in reversed(order):
        if i in needed:
            needed.update(parents[i])
    active = [i for i in order if i in needed]
    solver = pywraplp.Solver.CreateSolver("GLOP")
    solver.SetNumThreads(1)
    rows = []
    values = {}
    weights = []
    usage = {}
    for t in range(width):
        for i in active:
            if heights[i] > t:
                continue
            v = solver.NumVar(0, 1, "")
            values[i, t] = v
            engine = engines[i]
            weight = objective.get(engine, 0) if t == width - 1 else 0
            solver.Objective().SetCoefficient(v, weight)
            weights.append(weight)
            slot_type = "arith" if pooled and engine in ARITH else engine
            demand = ARITH[engine] if slot_type == "arith" else 1
            row = usage.setdefault((slot_type, t), [])
            row.append((v, demand))
            prev = values.get((i, t - 1))
            if prev is not None:
                rows.append((0, [(prev, 1), (v, -1)]))
                row.append((prev, -demand))
            for p in parents[i]:
                rows.append((0, [(v, 1), (values[p, t - 1], -1)]))

    for (engine, _), terms in usage.items():
        if engine not in relaxed:
            rows.append((60 if engine == "arith" else CAPACITY[engine], terms))
    for rhs, terms in rows:
        c = solver.RowConstraint(-solver.infinity(), rhs, "")
        for var, coeff in terms:
            c.SetCoefficient(var, coeff)
    solver.Objective().SetMaximization()
    if solver.Solve() != pywraplp.Solver.OPTIMAL:
        raise RuntimeError("edge window LP did not solve to optimality")

    # A nonnegative row multiplier always gives a valid upper bound.
    # Round the candidate LP dual and check *every* coefficient exactly.
    residual = [w * SCALE for w in weights]
    constant = 0
    for constraint, (rhs, terms) in zip(solver.constraints(), rows, strict=True):
        y = max(0, round(constraint.dual_value() * SCALE))
        constant += y * rhs
        for var, coeff in terms:
            residual[var.index()] -= y * coeff
    return (constant + sum(max(0, r) for r in residual)) // SCALE


def lane_relaxation(graph, memory_raw):
    """Split every VALU into eight independent lane computations, even FMAs.

    All other operations remain atomic. Each lane reads the same scratch
    definitions used by its original lane. Memory edges remain optional.
    """
    ops = graph["ops"]
    engines = []
    parents = []
    original = {}
    writer = {}
    order = sorted(range(len(ops)), key=lambda i: (ops[i]["cycle"], i))
    for _, group in groupby(order, key=lambda i: ops[i]["cycle"]):
        pending = {}
        for i in group:
            op = ops[i]
            if op["engine"] == "valu":
                name, dest, *args = op["slot"]
                if len(op["writes"]) != 8:
                    raise ValueError("unexpected vector write width")
                atoms = [("alu", [arg if name == "vbroadcast" else arg + lane for arg in args],
                          [dest + lane]) for lane in range(8)]
            else:
                atoms = [(op["engine"], op["reads"], op["writes"])]
            original[i] = len(engines)
            for engine, reads, writes in atoms:
                node = len(engines)
                engines.append(engine)
                parents.append({writer[a] for a in reads if a in writer})
                for a in writes:
                    if a in pending:
                        raise ValueError("two writes to same word in a bundle")
                    pending[a] = node
        writer.update(pending)
    if memory_raw:
        for p, i in graph["raw"]:
            if ops[p]["engine"] == "store" and ops[i]["engine"] == "load":
                parents[original[i]].add(original[p])
    return engines, parents, list(range(len(engines)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph")
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--memory-raw", action="store_true",
                        help="also retain ordered may-alias store->load edges")
    parser.add_argument("--pooled", action="store_true",
                        help="one pooled arithmetic resource, preserving instruction atoms")
    parser.add_argument("--lanes", action="store_true",
                        help="also relax vector instructions into eight independent lane atoms")
    parser.add_argument("--resource", choices=["arith", *CAPACITY], default="arith")
    parser.add_argument("--relax", nargs="+", choices=["load", "store", "flow"], default=(),
                        help="drop these slot limits for a mechanism ablation")
    args = parser.parse_args()
    if args.lanes and not args.pooled:
        parser.error("--lanes requires --pooled")
    if args.width < 1:
        parser.error("--width must be positive")
    if args.resource in args.relax:
        parser.error("cannot relax the objective resource")
    if args.pooled and args.resource in ARITH:
        parser.error("use --resource arith with --pooled")
    with open(args.graph) as f:
        graph = json.load(f)
    ops = graph["ops"]
    engines = [op["engine"] for op in ops]
    order = sorted(range(len(ops)), key=lambda i: (ops[i]["cycle"], i))
    preds = [[] for _ in ops]
    succs = [[] for _ in ops]
    for p, i in graph["raw"]:
        if engines[p] == "store" and engines[i] == "load" and not args.memory_raw:
            continue
        if ops[p]["cycle"] >= ops[i]["cycle"]:
            raise ValueError("non-forward RAW edge")
        preds[i].append(p)
        succs[p].append(i)
    if args.lanes:
        engines, preds, order = lane_relaxation(graph, args.memory_raw)
        succs = [[] for _ in engines]
        for i, ps in enumerate(preds):
            for p in ps:
                succs[p].append(i)
    objective = ARITH if args.resource == "arith" else {args.resource: 1}
    cap = 60 if args.resource == "arith" else CAPACITY[args.resource]
    total = sum(objective.get(e, 0) for e in engines)
    misses = []
    for name, parents, seq in [("head", preds, order), ("tail", succs, order[::-1])]:
        upper = upper_bound(engines, parents, seq, args.width, args.pooled, objective, args.relax)
        miss = cap * args.width - upper
        print(f"{name} maximum <= {upper}, unavoidable idle >= {miss}")
        misses.append(miss)
    floor = (total + sum(misses) + cap - 1) // cap
    print(f"total {total}, capacity {cap}, conditional floor {floor} (T >= {2 * args.width})")


if __name__ == "__main__":
    main()
