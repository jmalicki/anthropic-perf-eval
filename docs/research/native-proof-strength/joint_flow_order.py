"""Construct one-tick seed calendars and certify tight paths for fixed incumbent lane orders."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from ortools.graph.python import max_flow
from ortools.sat import cp_model_pb2

from endpoint import read_model, require
from prefix import CAPACITY, task_list
from scripts.research.cpsat_incumbent_neighborhood import enabled, hint_values, in_domain
from scripts.research.cpsat_schedule_crossover import makespan_objective, verify_assignment


def tight_graph(model, hint, *, include_order=True):
    fixed = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1] or v.domain[0] == v.domain[-1]}
    anchors = {i: ("domain", i) for i, v in enumerate(model.variables) if hint[i] == v.domain[0]}
    predecessors = defaultdict(list)

    def difference(x, y, lag, kind, index):
        slack = hint[x] - hint[y] - lag
        require(slack >= 0, "hint violates extracted difference")
        if slack == 0 and x != y:
            predecessors[x].append((y, lag, kind, index))

    def lower(x, minimum, kind, index):
        require(hint[x] >= minimum, "hint violates extracted minimum")
        if hint[x] == minimum:
            anchors.setdefault(x, (kind, index))

    for index, row in enumerate(model.constraints):
        if not enabled(row.enforcement_literal, hint):
            continue
        if row.HasField("linear"):
            lin = row.linear
            constant = 0
            terms = Counter()
            for var, coef in zip(lin.vars, lin.coeffs, strict=True):
                if var in fixed:
                    constant += coef * hint[var]
                else:
                    terms[var] += coef
            terms = {i: k for i, k in terms.items() if k}
            lo, hi = lin.domain[0], lin.domain[-1]
            if len(terms) == 1:
                ((x, k),) = terms.items()
                if k > 0 and lo > -(1 << 60):
                    lower(x, -((constant - lo) // k), "linear", index)
                if k < 0 and hi < 1 << 60:
                    lower(x, -((hi - constant) // -k), "linear", index)
            if sorted(terms.values()) == [-1, 1]:
                x = next(i for i, k in terms.items() if k == 1)
                y = next(i for i, k in terms.items() if k == -1)
                if lo > -(1 << 60):
                    difference(x, y, lo - constant, "linear", index)
                if hi < 1 << 60:
                    difference(y, x, constant - hi, "linear", index)
        elif row.HasField("lin_max"):
            m = row.lin_max
            t = m.target
            if len(t.vars) != 1 or list(t.coeffs) != [1] or t.vars[0] in fixed:
                continue
            x = t.vars[0]
            for e in m.exprs:
                if len(e.vars) == 1 and list(e.coeffs) == [1] and e.vars[0] not in fixed:
                    difference(x, e.vars[0], e.offset - t.offset, "lin_max", index)
                elif all(i in fixed for i in e.vars):
                    value = e.offset + sum(hint[i] * k for i, k in zip(e.vars, e.coeffs, strict=True))
                    lower(x, value - t.offset, "lin_max", index)

    active = defaultdict(list)
    for engine, clock, guard in task_list(model):
        if guard is None or enabled([guard], hint):
            active[engine].append(clock)
    order = {}
    if not include_order:
        return fixed, anchors, predecessors, active, order
    for engine, clocks in active.items():
        sequence = sorted(clocks, key=lambda i: (hint[i], i))
        order[engine] = defaultdict(list)
        # Assign the chronological incumbent list cyclically to capacity-many
        # issue lanes. An arc relates consecutive jobs on a particular lane.
        for pos, (y, x) in enumerate(zip(sequence, sequence[CAPACITY[engine] :])):
            require(hint[x] >= hint[y] + 1, "source hint exceeds engine capacity")
            if hint[x] == hint[y] + 1:
                order[engine][x].append((y, 1, engine, pos))
    return fixed, anchors, predecessors, active, order


def closure(goal, predecessors, order, engines):
    paths = {goal: None}
    queue = deque([goal])
    while queue:
        x = queue.popleft()
        edges = list(predecessors.get(x, ()))
        for engine in engines:
            edges.extend(order[engine].get(x, ()))
        for y, lag, kind, index in edges:
            if y not in paths:
                paths[y] = (x, lag, kind, index)
                queue.append(y)
    return paths


def anchored_chains(model, hint, goal, anchors, predecessors, order):
    engines = sorted(order)
    require(
        not (set(closure(goal, predecessors, order, ())) & anchors.keys()),
        "the empty order set already anchors the objective",
    )
    minimal = []
    chains = []
    for size in range(1, len(engines) + 1):
        for subset in combinations(engines, size):
            if any(s.issubset(subset) for s in minimal):
                continue
            paths = closure(goal, predecessors, order, subset)
            start = next((i for i in paths if i in anchors), None)
            if start is None:
                continue
            minimal.append(set(subset))
            x = start
            path = []
            while paths[x] is not None:
                y, lag, kind, index = paths[x]
                require(hint[y] == hint[x] + lag, "path lost its tightness")
                path.append([x, y, lag, kind, index])
                x = y
            total = sum(arc[2] for arc in path)
            require(x == goal and hint[start] + total == hint[goal], "path does not reach the incumbent objective")
            chains.append(
                {
                    "resource_orders": subset,
                    "start_clock": model.variables[start].name,
                    "start_index": start,
                    "anchor": anchors[start],
                    "anchor_minimum": hint[start],
                    "total_lag": total,
                    "arc_count": len(path),
                    "arc_kinds": dict(Counter(a[3] for a in path)),
                    "path": path,
                }
            )
    return chains


def cut_calendar(model, hint, goal, fixed, anchors, predecessors, order, hard):
    cut = max_flow.SimpleMaxFlow()
    sink = len(hint)
    # A cut crossing a mandatory edge must cost more than all soft edges.
    infinity = 1 + sum(len(rows) for e, by_clock in order.items() if e not in hard for rows in by_clock.values())
    for x, edges in predecessors.items():
        for y, *_ in edges:
            cut.add_arc_with_capacity(x, y, infinity)
    for i, v in enumerate(model.variables):
        if i in fixed or i in anchors or not in_domain(v.domain, hint[i] - 1):
            cut.add_arc_with_capacity(i, sink, infinity)
    for engine, by_clock in order.items():
        for x, edges in by_clock.items():
            for y, *_ in edges:
                cut.add_arc_with_capacity(x, y, infinity if engine in hard else 1)
    require(
        cut.solve(goal, sink) == cut.OPTIMAL and cut.optimal_flow() < infinity, "hard lane order forces the incumbent"
    )
    # Use the largest source side of a minimum cut. Isolated nonissue
    # variables have no effect on the calendar passed to full proto completion.
    moved = set(range(sink)) - set(cut.get_sink_side_min_cut())
    return moved, cut.optimal_flow()


def analyze(raw, directory=None, write_paths=None):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(model)
    verify_assignment(model, hint)
    goal = makespan_objective(model)
    fixed, anchors, predecessors, active, order = tight_graph(model, hint)
    hard = ("cumul_flow", "cumul_store", "cumul_load")
    minimal = set(closure(goal, predecessors, order, hard))
    require(not (minimal & anchors.keys()), "retimed closure conflicts with a fixed lower bound")
    largest, cut_value = cut_calendar(model, hint, goal, fixed, anchors, predecessors, order, hard)
    calendars = {}
    for name, moved in (("closure", minimal), ("minimum_cut", largest)):
        changes = {i: hint[i] - 1 for clocks in active.values() for i in clocks if i in moved}
        require(all(in_domain(model.variables[i].domain, t) for i, t in changes.items()), "moved clock outside domain")
        if directory:
            expected = json.loads((directory / f"joint-flow-calendar-{len(changes)}.json").read_text())
            require(expected["source_sha256"] == sha256(raw).hexdigest(), "seed source differs")
            require({int(i): t for i, t in expected["advanced_active_clocks"].items()} == changes, "seed differs")
        calendars[name] = {"changed_active_clocks": len(changes)}
    chains = anchored_chains(model, hint, goal, anchors, predecessors, order)
    if write_paths:
        with write_paths.open("x") as f:
            json.dump(chains, f)
    for chain in chains:
        path = chain.pop("path")
        chain["path_sha256"] = sha256(json.dumps(path).encode()).hexdigest()
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "source_objective": hint[goal],
        "hard_engine_orders": hard,
        "fixed_binary_or_singleton": len(fixed),
        "calendars": calendars,
        "minimum_cut_unit_cost": cut_value,
        "minimal_order_sets_with_anchored_path": chains,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--verify-calendars", type=Path)
    p.add_argument("--write-paths", type=Path)
    args = p.parse_args()
    print(
        json.dumps(analyze(read_model(args.source), args.verify_calendars, args.write_paths), indent=2, sort_keys=True)
    )


if __name__ == "__main__":
    main()
