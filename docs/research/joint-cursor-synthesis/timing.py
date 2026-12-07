"""Joint finite placement and scheduling for the paid reduced cursor grammar."""

import argparse
from collections import defaultdict
from dataclasses import asdict
import hashlib
from itertools import product
import json
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.kernel_lift import CAP, check_schedule
from scripts.reschedule_kernel import emit
from solve import MODES, ROWS, V, Layout, Lower, geometry, replay

CLASSES = ("rank", "anchor", "carry")


def startup_floor(classes, depth):
    """Count distinct FLOW issues required before the first read of this stage."""
    payloads = 3 * sum(ROWS[: depth + 1])
    anchors = sum(ROWS[level] for level in range(min(depth + 1, 2)) if classes[level] == "anchor")
    captures = (payloads + V - 1) // V
    stores = (payloads + anchors + V - 1) // V
    base_addresses = 1 + classes[:depth].count("rank")
    # Carries need two bias addresses and one select on the first reader's path.
    flows = captures + stores + anchors + base_addresses + 3 * classes[:depth].count("carry") + 1
    # All start at 2 or later. Every issue lies at least two ticks before the read.
    return 3 + flows


def template(capacity, classes):
    """Produce exact non-placement dependencies with every block present."""
    starts, offset = [], 0
    for depth, n in enumerate(ROWS):
        width = 3 + (depth < 2 and classes[depth] == "anchor")
        starts.append(list(range(offset, offset + n * width, width)))
        offset += n * width
    modes = [2 if kind == "carry" else kind for kind in classes]
    physical = Layout(capacity, starts, modes, [3] * 3, [[0, 3]] * 2, list(range(capacity // V)))
    lower = Lower()
    graph = lower.lower(physical)
    return lower, graph


def resources(model, graph, optional, clocks, horizon):
    by_engine = defaultdict(list)
    for op, tick in zip(graph.ops, clocks, strict=True):
        if op.index in optional:
            interval = model.new_optional_fixed_size_interval_var(tick, 1, optional[op.index], f"issue{op.index}")
        else:
            interval = model.new_fixed_size_interval_var(tick, 1, f"issue{op.index}")
        by_engine[op.engine].append(interval)
        model.add(tick < horizon)
    for engine, intervals in by_engine.items():
        model.add_cumulative(intervals, [1] * len(intervals), CAP[engine])


def overlaps(model, var, start, stop, domain_hi, label):
    present = model.new_bool_var(label)
    model.add_linear_expression_in_domain(var, cp_model.Domain(start, stop)).only_enforce_if(present)
    outside = []
    if start > 0:
        outside.append((0, start - 1))
    if stop < domain_hi:
        outside.append((stop + 1, domain_hi))
    model.add_linear_expression_in_domain(var, cp_model.Domain.from_intervals(outside)).only_enforce_if(~present)
    return present


def window_bound(graph, mandatory, optional, releases):
    """Two-sided issue floor using only precedence forced in every placement."""
    head = [releases.get(i, 0) for i in range(graph.n)]
    tail = [0] * graph.n
    for (u, v), delay in sorted(mandatory.items()):
        assert u < v
        head[v] = max(head[v], head[u] + delay)
    for (u, v), delay in sorted(mandatory.items(), reverse=True):
        tail[u] = max(tail[u], tail[v] + delay)
    best = {}
    by_engine = defaultdict(list)
    for op in graph.ops:
        if op.index not in optional:
            by_engine[op.engine].append(op.index)
    for engine, ids in by_engine.items():
        for h, t in product({head[i] for i in ids}, {tail[i] for i in ids}):
            demand = sum(head[i] >= h and tail[i] >= t for i in ids)
            if demand:
                bound = h + t + (demand + CAP[engine] - 1) // CAP[engine]
                if bound > best.get("bound", 0):
                    best = {"bound": bound, "engine": engine, "head": h, "tail": t, "issues": demand}
    return best, head, tail


def joint_model(capacity, classes, bound):
    g = geometry(capacity, "open")
    m = g.model
    for i, kind in enumerate(classes):
        if kind == "carry":
            m.add(sum(g.pick[i][factor] for factor in MODES[2:]) == 1)
        else:
            m.add(g.pick[i][kind] == 1)
    widths = [3 + (i < 2 and classes[i] == "anchor") for i in range(len(ROWS))]
    live = sum(n * width for n, width in zip(ROWS, widths, strict=True))
    usable = capacity - V + max(widths)
    m.add_no_overlap(
        [
            m.new_fixed_size_interval_var(start, width, f"record{depth}_{row}")
            for depth, (width, starts) in enumerate(zip(widths, g.starts, strict=True))
            for row, start in enumerate(starts)
        ]
    )
    for block, members in enumerate(g.block_members):
        allowed = min(V, usable - block * V)
        m.add(sum(members) >= live - (usable - allowed))
    lower, graph = template(capacity, classes)
    optional = {i: g.occupied[b] for b, store in lower.setup_writes.items() for i in (store - 1, store)}
    clocks = [m.new_int_var(0, bound - 1, f"clock{i}") for i in range(graph.n)]
    horizon = m.new_int_var(1, bound, "horizon")
    m.add(horizon >= g.floor)
    resources(m, graph, optional, clocks, horizon)
    stores = set(lower.setup_writes.values())
    field_writers = set(lower.field_writes.values())
    mandatory = {}
    for (u, v), latency in graph.edges.items():
        if (u, v) in graph.memory or (u in field_writers and v in stores):
            continue
        guards = [optional[i] for i in (u, v) if i in optional]
        m.add(clocks[v] >= clocks[u] + latency).only_enforce_if(guards)
        if not guards:
            mandatory[u, v] = latency
    for cell, writer in lower.field_writes.items():
        for b, store in lower.setup_writes.items():
            in_block = m.new_bool_var(f"writer{writer}_block{b}")
            m.add(g.field_blocks[cell] == b).only_enforce_if(in_block)
            m.add(g.field_blocks[cell] != b).only_enforce_if(~in_block)
            m.add(clocks[store] >= clocks[writer] + 1).only_enforce_if(in_block)
    previous_ready = None
    for depth, row_starts in enumerate(g.starts):
        ready = m.new_int_var(0, bound - 1, f"stage_ready{depth}")
        readers = [read for read, level in lower.query_reads.items() if level == depth]
        m.add_min_equality(ready, [clocks[read] for read in readers])
        m.add(ready >= startup_floor(classes, depth))
        if previous_ready is not None:
            m.add(ready >= previous_ready + 3)
        previous_ready = ready
        fields = [op for (level, _, _), op in lower.field_writes.items() if level == depth]
        # Every possible record's live field crosses its containing VSTORE
        # before any stage read under the finite-footprint alias graph.
        for field in fields:
            m.add(ready >= clocks[field] + 2)
        for b, store in lower.setup_writes.items():
            begin = max(0, b * V - V + 1)
            end = min(capacity - V, (b + 1) * V - 1)
            overlap = [
                overlaps(m, start, begin, end, capacity - V, f"overlap{depth}_{row}_{b}")
                for row, start in enumerate(row_starts)
            ]
            for use in overlap:
                m.add(clocks[store] + 1 <= ready).only_enforce_if([g.occupied[b], use])
        for read in readers:
            mandatory.update({(field, read): 2 for field in fields})
    releases = {read: startup_floor(classes, depth) for read, depth in lower.query_reads.items()}
    window, head, tail = window_bound(graph, mandatory, optional, releases)
    m.add(horizon >= window["bound"])
    for i, tick in enumerate(clocks):
        if i not in optional:
            m.add(tick >= head[i])
            m.add(tick + tail[i] < horizon)
    m.minimize(horizon)
    return g, lower, optional, clocks, window


def solve(capacity, classes, horizon, budget, out):
    g, stub, optional, clocks, window = joint_model(capacity, classes, horizon)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(g.model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_stats())
    row = {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "budget": budget,
        "best_bound": solver.best_objective_bound,
        "tested_horizon": horizon,
        "placement_independent_window": window,
        "startup_floors": [startup_floor(classes, depth) for depth in range(len(ROWS))],
    }
    row["certified_bound"] = max(
        window["bound"],
        horizon + 1 if status == cp_model.INFEASIBLE else int(solver.best_objective_bound),
    )
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        layout = g.layout(solver)
        dates = [solver.value(c) for i, c in enumerate(clocks) if i not in optional or solver.value(optional[i])]
        real = Lower()
        graph = real.lower(layout)
        assert len(dates) == graph.n
        assert g.capacity == capacity and len(stub.query_reads) == len(real.query_reads)
        assert not check_schedule(graph, dates)
        code = emit(graph, dates)
        assert len(code) == solver.objective_value
        encoded = (json.dumps(code, separators=(",", ":"), sort_keys=True) + "\n").encode()
        out.write_bytes(encoded)
        row.update(charged=replay(layout, code), layout=asdict(layout), tape_sha256=hashlib.sha256(encoded).hexdigest())
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--capacity", type=int, choices=(48, 56), default=56)
    p.add_argument("--horizon", type=int, default=33)
    p.add_argument("--budget", type=float, default=8)
    p.add_argument("--case", action="append", choices=["-".join(classes) for classes in product(CLASSES, repeat=2)])
    a = p.parse_args()
    if a.horizon < 1 or a.budget <= 0:
        p.error("horizon and deterministic budget must be positive")
    a.output.mkdir(parents=True, exist_ok=True)
    receipt = {}
    for classes in product(CLASSES, repeat=2):
        label = "-".join(classes)
        if a.case and label not in a.case:
            continue
        receipt[label] = solve(a.capacity, classes, a.horizon, a.budget, a.output / f"{label}.json")
        (a.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(label, receipt[label]["status"], receipt[label]["best_bound"], flush=True)


if __name__ == "__main__":
    main()
