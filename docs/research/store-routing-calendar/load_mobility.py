"""Free bank reload slots by moving only existing LOAD issues on the frozen graph."""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.kernel_lift import check_schedule, load_graph
from scripts.reschedule_kernel import emit
from solver.count_bounds.replay import simulate_samples

from probe import identify_sites, screen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("kernel", "schedule", "graph", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    kernel = json.loads(args.kernel.read_bytes())
    tape = kernel["instrs"]
    ssa = json.loads(args.schedule.read_bytes())
    sites = identify_sites(tape, ssa)
    graph = load_graph(args.graph)
    key = lambda op: (op.cycle, op.engine, tuple(op.slot))
    issued = Counter((t, e, tuple(slot)) for t, b in enumerate(tape) for e, slots in b.items() for slot in slots)
    if Counter(map(key, graph.ops)) != issued:
        raise ValueError("the lifted graph and source tape differ")
    packet_ids = {
        op["id"]
        for op in ssa["ssa_ops"]
        if op["source_info"].get("round") == 5
        and op["source_info"].get("phase") == "tree_access"
        and op["opcode"] == "vload"
    }
    frozen = {
        (op["cycle"], op["engine"], (op["slot"][0], *map(int, op["slot"][1:])))
        for op in ssa["ops"]
        if op["id"] in packet_ids
    }
    assert len(frozen) == len(packet_ids)
    variable = {i for i, op in enumerate(graph.ops) if op.engine == "load" and key(op) not in frozen}
    lo = {i: 0 for i in variable}
    hi = {i: len(tape) - 1 for i in variable}
    variable_edges = []
    for (s, d), lag in graph.edges.items():
        if d in variable and s in variable:
            variable_edges.append((s, d, lag))
        elif d in variable:
            lo[d] = max(lo[d], graph.ops[s].cycle + lag)
        elif s in variable:
            hi[s] = min(hi[s], graph.ops[d].cycle - lag)

    def place(model, pool):
        starts = {i: model.new_int_var(lo[i], hi[i], f"original-load-{i}") for i in sorted(variable)}
        for s, d, lag in variable_edges:
            model.add(starts[d] >= starts[s] + lag)
        for i, op in enumerate(graph.ops):
            if op.engine == "load":
                pool.append((model.new_fixed_size_interval_var(starts.get(i, op.cycle), 1, f"load-{i}"), 1))
            if i in starts:
                model.add_hint(starts[i], op.cycle)
        return starts

    result = screen(tape, sites, ("half",), None, 3, place_incumbent_loads=place)
    starts = [op.cycle for op in graph.ops]
    for i, tick in result.pop("load_cycles", {}).items():
        starts[i] = tick
    errors = check_schedule(graph, starts)
    if errors:
        raise ValueError(f"invalid load-only retime: {errors[0]}")
    output = kernel | {"instrs": emit(graph, starts), "values_only": True}
    observed = simulate_samples(output, index_store_words=256)
    result["moved_loads"] = sum(op.cycle != tick for op, tick in zip(graph.ops, starts))
    result["replay"] = observed
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    args.out.with_suffix(".kernel.json").write_text(json.dumps(output, separators=(",", ":")) + "\n")
    print({k: v for k, v in result.items() if k != "solutions"}, flush=True)


if __name__ == "__main__":
    main()
