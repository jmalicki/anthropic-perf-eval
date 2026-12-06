"""Measure which users keep a gather's address computation live on the checked native tape."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from discover import Index
from packed_forwarding import lookup_ports
from packed_lookup import discover
from packed_placement import KERNEL_SHA, SSA_SHA, WIDTH, Layout, Physical, recorded_shape, require
from problem import SLOT_LIMITS
from solver.port_work import live_work, minimum_changes, minimum_pattern_changes, minimum_resource_patterns, project

ROUNDS = (5, 7, 9, 10)


def bind_groups(index, physical, parents):
    users = defaultdict(set)
    for child, deps in parents.items():
        for dep in deps:
            users[dep].add(child)
    groups = {}
    for positions in index.gathers.values():
        loads = [index.ops[p] for p in positions]
        labels = {(op["source_info"]["round"], op["source_info"]["group"]) for op in loads}
        require(len(labels) == 1, "mixed gather cohort")
        label = labels.pop()
        if label[0] not in ROUNDS:
            continue
        edges = set()
        for op in loads:
            child = physical.refs[op["id"]]
            code, _, word = physical.slot(child)
            producer = physical.reaches(word, child[0])
            require(code == "vload" and producer in parents[child], "unbound physical address port")
            edges.add((child, producer))
        all_edges = {(c, p) for _, p in edges for c in users[p]}
        require(label not in groups and len(edges) == WIDTH, "duplicate gather")
        groups[label] = edges, all_edges - edges
    require(len(groups) == len(ROUNDS) * 32, "incomplete native census")
    return groups


def study(source, tape, budget):
    f = Physical(source, tape)
    parents = {r: {p for w in reads if (p := f.reaches(w, r[0])) is not None} for r, (_, reads) in f.effects.items()}
    weights = {r: WIDTH if r[1] == "valu" else int(r[1] == "alu") for r in parents}
    groups = bind_groups(Index(source), f, parents)
    labels = sorted(groups)
    by_round = {}
    for visit in ROUNDS:
        extra = [c for (v, _), (_, other) in groups.items() if v == visit for c, _ in other]
        by_round[visit] = dict(sorted(Counter(f"{c[1]} {f.slot(c)[0]}" for c in extra).items()))
    shape = recorded_shape(source)
    if shape is None:
        raise ValueError("missing benchmark shape")
    records = [discover(source, Layout.from_params(*shape, upstream=u))["records"] for u in (False, True)]
    require(records[0] == records[1], "lookup relaxation differs by ABI")
    _, mix, ports, inputs = lookup_ports(f, records[0])
    capacity = 860 * (WIDTH * SLOT_LIMITS["valu"] + SLOT_LIMITS["alu"])
    rows = {}
    for context, free, inputs_kept in (("ordinary", set(), set()), ("free_shallow", mix | ports, inputs)):
        deps = {r: p - free for r, p in parents.items() if r not in free}
        roots = ({r for r in parents if r[1] == "store"} | inputs_kept) - free
        rows[context] = cases = {}
        for scope in ("load", "other", "all"):
            edge_group = {}
            for i, label in enumerate(labels):
                load, other = groups[label]
                edges = load if scope == "load" else other if scope == "other" else load | other
                for c, p in edges:
                    if c in deps and p in deps[c]:
                        require((c, p) not in edge_group, "ambiguous replacement")
                        edge_group[c, p] = i
            costs = project(deps, roots, edge_group, {r: weights[r] for r in deps})
            floors = {}
            for size in range(len(ROUNDS) + 1):
                for rounds in combinations(ROUNDS, size):
                    chosen = {i for i, (v, _) in enumerate(labels) if v in rounds}
                    mask = sum(1 << i for i in chosen)
                    units = sum(w for terms, w in costs.items() if any(not (t & mask) for t in terms))
                    require(units == live_work(deps, roots, edge_group, weights, chosen), "projection mismatch")
                    floors[",".join(map(str, rounds)) or "none"] = units
            solves = {}
            for name, formulation in (("paths", minimum_changes), ("patterns", minimum_pattern_changes)):
                opt = formulation(costs, len(labels), capacity, budget)
                if "changed" in opt:
                    chosen = set(opt.pop("changed"))
                    opt["remaining_lanes"] = live_work(deps, roots, edge_group, weights, chosen)
                    require(opt["remaining_lanes"] <= capacity, "invalid resource witness")
                    opt["groups"] = [labels[i] for i in sorted(chosen)]
                    opt["n"] = len(chosen)
                opt["dtime"] = round(opt["dtime"], 12)
                solves[name] = opt
            cases[scope] = {"remaining_lanes": floors, "minimum_changes": solves, "predicate_classes": len(costs)}
            if scope == "load":
                resource_weights = [
                    weights,
                    *({r: int(r[1] == engine) for r in parents} for engine in ("flow", "load")),
                ]
                resource_costs = [
                    costs,
                    *(project(deps, roots, edge_group, {r: w[r] for r in deps}) for w in resource_weights[1:]),
                ]
                scenarios = {}
                for name, fees in (
                    ("free", (0, 0, 0)),
                    ("one_vector_issue", (8, 0, 0)),
                    ("one_flow_issue", (0, 1, 0)),
                    ("one_load_issue", (0, 0, 1)),
                    ("two_vector_issues", (16, 0, 0)),
                    ("two_flow_issues", (0, 2, 0)),
                    ("two_load_issues", (0, 0, 2)),
                    ("one_vector_plus_one_flow", (8, 1, 0)),
                ):
                    limits = [capacity, 860 * SLOT_LIMITS["flow"], 860 * SLOT_LIMITS["load"]]
                    resources = list(zip(resource_costs, limits, fees, strict=True))
                    opt = minimum_resource_patterns(resources, len(labels), budget)
                    if "changed" in opt:
                        selected = set(opt.pop("changed"))
                        actual = [
                            live_work(deps, roots, edge_group, w, selected) + len(selected) * fee
                            for w, fee in zip(resource_weights, fees, strict=True)
                        ]
                        require(all(v <= limit for v, limit in zip(actual, limits, strict=True)), "bad paid witness")
                        opt.update(groups=[labels[i] for i in sorted(selected)], n=len(selected), work=actual)
                    opt["dtime"] = round(opt["dtime"], 12)
                    scenarios[name] = opt
                cases[scope]["resource_prices"] = scenarios
    return {
        "source": SSA_SHA,
        "kernel": KERNEL_SHA,
        "budget": budget,
        "capacity": capacity,
        "other_consumers_by_round": by_round,
        "contexts": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    s, k = args.source.read_bytes(), args.kernel.read_bytes()
    require((sha256(s).hexdigest(), sha256(k).hexdigest()) == (SSA_SHA, KERNEL_SHA), "unmatched input")
    print(json.dumps(study(json.loads(s), json.loads(k)["instrs"], args.budget), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
