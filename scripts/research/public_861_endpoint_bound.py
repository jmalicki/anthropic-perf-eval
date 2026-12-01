"""Bound fixed-work retiming across every certified public-861 dispatch path."""

import argparse
import json
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import (
    CAP, NON_SHIFTABLE, VLEN, Graph, asap, check_schedule, condense, heights, scratch_edges,
)
from scripts.research.check_public_target_families import check
from verification.memory_alias import KOp

CERTIFICATE = Path(__file__).resolve().parents[2] / "docs/studies/public-861-target-certificate.json"
LANES = {"alu": 1, "valu": VLEN}
ARITHMETIC_WIDTH = CAP["alu"] + VLEN * CAP["valu"]
REJOIN = 61848


def certified_layers(kernel, certificate):
    """The layer at each counted cycle contains all certified PC alternatives."""
    if check(kernel, certificate)["counted_cycles"] != [861, 861]:
        raise ValueError("expected the 861-cycle certificate")
    entry = certificate["indirect"][0]["step"]
    layers = [[pc] for pc in range(entry + 1)]
    for event in certificate["indirect"]:
        for offset in (0, 1):
            layers.append([pc + offset for pc in event["targets"]])
    layers.extend([pc] for pc in range(REJOIN, len(kernel["instrs"])))
    if len(layers) != 861:
        raise ValueError("unexpected layer geometry")
    return layers


@cache
def scratch_access(engine, slot):
    writes, reads = slot_effects(engine, slot)
    if slot[0] == "jump_indirect":
        reads = [(slot[1], 1)]
    return (
        frozenset(word for base, width in reads for word in range(base, base + width)),
        tuple(word for base, width in writes for word in range(base, base + width)),
    )


def guaranteed_graph(code, layers):
    """Keep only scratch edges present on every path through the supplied layers."""
    ops = []
    for cycle, pcs in enumerate(layers):
        original = code[pcs[0]]
        shape = bundle_shape(original)
        if any(bundle_shape(code[pc]) != shape for pc in pcs):
            raise ValueError(f"nonuniform engine counts at layer {cycle}")
        written = set()
        for engine, slots in original.items():
            for index, slot in enumerate(slots):
                accesses = [scratch_access(engine, tuple(code[pc][engine][index])) for pc in pcs]
                writes = accesses[0][1]
                if any(other != writes for _, other in accesses) or written.intersection(writes):
                    raise ValueError(f"noninvariant or conflicting scratch writes at layer {cycle}")
                written.update(writes)
                reads = frozenset.intersection(*(r for r, _ in accesses))
                ops.append(KOp(len(ops), cycle, engine, slot, sorted(reads), list(writes)))
    edges, raw = scratch_edges(ops)
    graph = Graph(ops, edges, 0, raw, {})
    if check_schedule(graph, [op.cycle for op in ops]):
        raise ValueError("lifted scratch edges reject the source placement")
    return graph


def bundle_shape(bundle):
    return {engine: len(slots) for engine, slots in bundle.items()}


def independent_lanes(graph):
    """Relax issue atomicity for binary VALU ops while retaining exact lane reads."""
    ops = []
    for op in graph.ops:
        if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE:
            opcode, dest, lhs, rhs = op.slot
            for lane in range(VLEN):
                reads = [lhs + lane, rhs + lane]
                if not set(reads).issubset(op.reads):
                    raise ValueError("cannot split variant-dependent VALU operands")
                ops.append(KOp(len(ops), op.cycle, "alu", [opcode, dest + lane, *reads],
                               reads, [dest + lane]))
        else:
            ops.append(KOp(len(ops), op.cycle, op.engine, op.slot, op.reads, op.writes))
    edges, raw = scratch_edges(ops)
    return Graph(ops, edges, 0, raw, {})


def endpoint_limits(graph):
    condensed = condense(graph)
    return asap(graph, condensed), heights(graph, condensed)


def raw_only_endpoints(graph):
    split = independent_lanes(graph)
    relaxed = Graph(split.ops, dict.fromkeys(split.raw, 1), 0, split.raw, {})
    early, height = endpoint_limits(relaxed)
    return (
        sum(LANES.get(op.engine, 0) for op in split.ops if early[op.index] == 0),
        sum(LANES.get(op.engine, 0) for op in split.ops if height[op.index] == 1),
    )


def terminal_capacity(graph, height, window, *, shift):
    """Maximize arithmetic in a projected end window with an unrestricted predecessor."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    eligible = [op for op in graph.ops if height[op.index] <= window]
    # The reverse cycle is one at the end. The sentinel represents all earlier
    # cycles and has no resource constraints.
    reverse_cycle = {}
    in_window = {}
    engine_uses = defaultdict(list)
    arithmetic = []
    for op in eligible:
        i = op.index
        reverse_cycle[i] = model.new_int_var(height[i], window + 1, f"cycle_{i}")
        outside = model.new_bool_var(f"outside_{i}")
        in_window[i] = ~outside
        model.add(reverse_cycle[i] == window + 1).only_enforce_if(outside)
        options = [outside]
        for cycle in range(height[i], window + 1):
            engines = [op.engine]
            if shift and op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE:
                engines.append("alu")
            for engine in engines:
                use = model.new_bool_var(f"issue_{i}_{cycle}_{engine}")
                options.append(use)
                model.add(reverse_cycle[i] == cycle).only_enforce_if(use)
                slots = 1 if engine == op.engine else VLEN
                engine_uses[cycle, engine].append(slots * use)
                arithmetic.append(LANES.get(op.engine, 0) * use)
        model.add_exactly_one(options)

    for (src, dst), latency in graph.edges.items():
        if src in reverse_cycle:
            model.add(reverse_cycle[src] >= reverse_cycle[dst] + latency).only_enforce_if(in_window[src])
    for (_, engine), slots in engine_uses.items():
        model.add(sum(slots) <= CAP[engine])
    model.maximize(sum(arithmetic))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 5
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"tail window {window} was {solver.status_name(status)}")
    return round(solver.objective_value)


def suffix_probe(code, layers):
    """Try a 55-bundle suffix with its boundary fixed and memory constraints relaxed."""
    from scripts.reschedule_kernel import cpsat

    suffix = guaranteed_graph(code, layers[-(len(code) - REJOIN):])
    horizon = max(op.cycle for op in suffix.ops)
    # The original schedule is one bundle too long for this target decision.
    hint = [min(op.cycle, horizon - 1) for op in suffix.ops]
    return {
        label: cpsat(suffix, hint, deterministic_time=5.0, time_limit=8.0,
                     workers=1, valu_shift=shift, log=False)[2]["status"]
        for label, shift in (("fixed_encoding", False), ("whole_vector_shift", True))
    }


def prove(kernel, certificate, *, probe_suffix=False):
    layers = certified_layers(kernel, certificate)
    result = summarize_schedule(kernel["instrs"], layers, probe_suffix=probe_suffix)
    result["original_drain_stores"] = original_drain_stores(
        kernel, layers, certificate["indirect"][0]["step"]
    )
    return result


def original_drain_stores(kernel, layers, entry):
    """Prove the addresses of the original final STORE bundle for comparison."""
    from scripts.research.extend_public_dispatch import prefix_values

    code = kernel["instrs"]
    stores = code[layers[-1][0]]["store"]
    _, known, _, _ = prefix_values(kernel, entry - 1, stores[0][1])
    pointers = {slot[1] for slot in stores}
    for pcs in layers[entry:]:
        for pc in pcs:
            for engine, slots in code[pc].items():
                for slot in slots:
                    _, writes = scratch_access(engine, tuple(slot))
                    if pointers.intersection(writes):
                        raise ValueError("drain pointer can change after the common prefix")
    result = []
    for op, pointer, _ in stores:
        address = known[pointer]
        if address is None or len(address) != 1:
            raise ValueError("drain address is not a singleton")
        result.append({"address": next(iter(address)), "words": VLEN if op == "vstore" else 1})
    return result


def summarize_schedule(code, layers, *, probe_suffix=False):
    """Account for a schedule after its path layers have been established."""
    graph = guaranteed_graph(code, layers)
    counts = Counter(op.engine for op in graph.ops)
    work = sum(LANES[e] * counts[e] for e in LANES)
    early, height = endpoint_limits(graph)
    first = sum(LANES.get(op.engine, 0) for op in graph.ops if early[op.index] == 0)
    raw_first, raw_last = raw_only_endpoints(graph)
    usage = Counter()
    for op in graph.ops:
        usage[op.cycle] += LANES.get(op.engine, 0)
    tail = {
        label: [terminal_capacity(graph, height, n, shift=shift) for n in range(1, 5)]
        for label, shift in (("fixed_encoding", False), ("whole_vector_shift", True))
    }
    tail_three = max(row[2] for row in tail.values())
    loss = 4 * ARITHMETIC_WIDTH - first - tail_three
    result = {
        "dynamic_slots": dict(counts),
        "work_lanes": work,
        "measured_idle": {
            "first": ARITHMETIC_WIDTH - usage[0],
            "interior": sum(ARITHMETIC_WIDTH - usage[i] for i in range(1, len(layers) - 3)),
            "last_three": [ARITHMETIC_WIDTH - usage[i] for i in range(len(layers) - 3, len(layers))],
        },
        "available_idle_at_860": 860 * ARITHMETIC_WIDTH - work,
        "first_maximum": first,
        "terminal_candidate_store_slots": sum(
            op.engine == "store" and height[op.index] == 1 for op in graph.ops
        ),
        "terminal_maxima_by_window_size": tail,
        "forced_idle_with_fixed_scratch_binding": loss,
        "lane_deficit_at_860": work + loss - 860 * ARITHMETIC_WIDTH,
        "raw_only_first_and_last_maxima_with_lane_splitting": [raw_first, raw_last],
    }
    if probe_suffix:
        result["suffix_55_probe"] = suffix_probe(code, layers)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--certificate", type=Path, default=CERTIFICATE)
    parser.add_argument("--probe-suffix", action="store_true")
    args = parser.parse_args()
    result = prove(json.loads(args.kernel.read_text()), json.loads(args.certificate.read_text()),
                   probe_suffix=args.probe_suffix)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
