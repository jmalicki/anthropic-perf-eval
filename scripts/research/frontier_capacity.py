"""Certify upper bounds on work issued in the first/last k cycles of a RAW DAG.

Read a graph saved by python -m scripts.kernel_lift.  Times in the capture
are used only for topological ordering. No operation has a pinned start.
"""

import argparse
import json
from itertools import groupby

from solver.dag_windows.model import Graph, Window
from solver.dag_windows.prove import SCALE, prices
from solver.dag_windows.verify import window_upper


# Arithmetic counts are integral eighths of a vector equivalent.
ARITH = {"alu": 1, "valu": 8}
CAPACITY = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}


def graph_input(engines, parents, pooled, relaxed, scope):
    caps = {e: cap for e, cap in CAPACITY.items() if e not in relaxed and not (pooled and e in ARITH)}
    caps["arith"] = 60
    nodes = {}
    for i, e in enumerate(engines):
        demand = {e: 1} if e in caps else {}
        if e in ARITH:
            demand["arith"] = ARITH[e]
        nodes[str(i)] = demand
    return {
        "schema": "mandatory-unit-dag/1",
        "scope": scope,
        "capacities": caps,
        "nodes": nodes,
        "edges": [[str(p), str(i), 1] for i, ps in enumerate(parents) for p in sorted(ps)],
    }


def upper_bound(engines, parents, order, width, pooled, objective, relaxed=()):
    """Compatibility adapter for a single directed kernel window."""
    data = graph_input(engines, parents, pooled, relaxed, "lifted kernel value DAG")
    if objective == ARITH:
        resource = "arith"
    elif len(objective) == 1 and list(objective.values()) == [1] and next(iter(objective)) in data["capacities"]:
        resource = next(iter(objective))
    else:
        resource = "objective"
        for i, engine in enumerate(engines):
            data["nodes"][str(i)][resource] = objective.get(engine, 0)
        data["capacities"][resource] = max(1, sum(d[resource] for d in data["nodes"].values()))
    win = Window(Graph(data), resource, "head", width)
    return window_upper(win, SCALE, prices(win))


def lane_relaxation(graph, memory_raw, starts=None):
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
                atoms = [
                    ("alu", [arg if name == "vbroadcast" else arg + lane for arg in args], [dest + lane])
                    for lane in range(8)
                ]
            else:
                atoms = [(op["engine"], op["reads"], op["writes"])]
            original[i] = len(engines)
            for engine, reads, writes in atoms:
                node = len(engines)
                if starts is not None:
                    starts.append(op["cycle"])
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
    parser.add_argument("--width", type=int)
    parser.add_argument("--memory-raw", action="store_true", help="also retain ordered may-alias store->load edges")
    parser.add_argument(
        "--pooled", action="store_true", help="one pooled arithmetic resource, preserving instruction atoms"
    )
    parser.add_argument(
        "--lanes", action="store_true", help="also relax vector instructions into eight independent lane atoms"
    )
    parser.add_argument("--resource", choices=["arith", *CAPACITY], default="arith")
    parser.add_argument(
        "--relax",
        nargs="+",
        choices=["load", "store", "flow"],
        default=(),
        help="drop these slot limits for a mechanism ablation",
    )
    parser.add_argument("--export-dag", help="write the mandatory DAG for solver.dag_windows and exit")
    parser.add_argument("--export-witness", help="also export capture issue times, keyed by exported DAG node")
    args = parser.parse_args()
    if args.export_witness and not args.export_dag:
        parser.error("--export-witness requires --export-dag")
    if args.lanes and not args.pooled:
        parser.error("--lanes requires --pooled")
    if not args.export_dag and (args.width is None or args.width < 1):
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
    starts = [op["cycle"] for op in ops]
    if args.lanes:
        starts = []
        engines, preds, order = lane_relaxation(graph, args.memory_raw, starts)
        succs = [[] for _ in engines]
        for i, ps in enumerate(preds):
            for p in ps:
                succs[p].append(i)
    if args.export_dag:
        edges = "scratch and ordered may-alias memory RAW" if args.memory_raw else "scratch RAW only"
        binding = "pooled lane atoms" if args.lanes else ("pooled arithmetic atoms" if args.pooled else "fixed engines")
        scope = f"{graph.get('name', 'kernel')}, {edges}, {binding}, relaxed quotas {sorted(args.relax)}"
        with open(args.export_dag, "w") as f:
            json.dump(graph_input(engines, preds, args.pooled, args.relax, scope), f, separators=(",", ":"))
        if args.export_witness:
            with open(args.export_witness, "w") as f:
                json.dump({str(i): t for i, t in enumerate(starts)}, f, separators=(",", ":"))
        return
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
