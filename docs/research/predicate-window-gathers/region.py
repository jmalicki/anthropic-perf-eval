"""Exactly reschedule the two fixed physical alternatives inside their common frame."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ortools.sat.python import cp_model
from problem import SLOT_LIMITS

from experiment import SOURCE, calendar
from scripts.kernel_lift import scratch_edges
from scripts.research.core_guided_retiming import ExtendedHeader, MemLayout, check_frame
from scripts.research.frame_provenance import bundle_effect
from scripts.research.scratch_order_cut import decode, tape_key
from source_frame import prove


@dataclass
class Region:
    tape: list
    ops: list
    begin: int
    end: int
    scratch: dict
    memory: dict
    caps: dict

    @property
    def span(self):
        return self.end - self.begin

    @property
    def edges(self):
        merged = self.scratch.copy()
        for pair, delay in self.memory.items():
            merged[pair] = max(merged.get(pair, 0), delay)
        return merged


def shared_frame(original, packed):
    common = min(len(original), len(packed))
    begin = 0
    while begin < common and original[begin] == packed[begin]:
        begin += 1
    suffix = 0
    while suffix < common - begin and original[-1 - suffix] == packed[-1 - suffix]:
        suffix += 1
    stop_original = len(original) - suffix
    stop_packed = len(packed) - suffix
    if not (begin < stop_original and begin < stop_packed):
        raise ValueError("expected two nonempty regional alternatives")
    return begin, stop_original, stop_packed


def local_memory(tape, operations):
    memory_ops = [op for op in operations if op.engine == "store" or (op.engine == "load" and op.slot[0] != "const")]
    by_tick = defaultdict(list)
    for op in memory_ops:
        by_tick[op.cycle].append(op)
    edges = {}
    for header in (7, 8):
        reads = {}
        stores = {}
        evidence = []

        def observe(tick, scratch, memory):
            for op in by_tick.get(tick, ()):
                event = bundle_effect({op.engine: [op.slot]}, scratch, memory, tick=tick)
                reads[op.index] = event.reads
                stores[op.index] = event.stores

        prove(tape, header, accesses=evidence, observe=observe)
        for tick, bundle in by_tick.items():
            observed_reads = set().union(*(reads[op.index] for op in bundle))
            observed_stores = set().union(*(stores[op.index] for op in bundle))
            if (observed_reads, observed_stores) != evidence[tick]:
                raise ValueError("per-slot address footprints do not cover the source bundle")
        for index, first in enumerate(memory_ops):
            for second in memory_ops[index + 1 :]:
                a, b = first.index, second.index
                if stores[a] & stores[b]:
                    # Preserve order of possibly aliasing writes. If the
                    # source stores coissue, preserve their bundle and slot order.
                    pair = a, b
                    if first.cycle == second.cycle:
                        edges[b, a] = 0
                        edges[pair] = max(edges.get(pair, 0), 0)
                    else:
                        edges[pair] = 1
                if stores[a] & reads[b]:
                    if first.cycle == second.cycle:
                        # Reads take place before the writes in this bundle.
                        edges.setdefault((b, a), 0)
                    else:
                        edges[a, b] = 1
                if reads[a] & stores[b]:
                    edges.setdefault((a, b), 0)
    return edges


def lift_region(tape, begin, end):
    all_ops = decode(tape, split_binary=False)
    ops = [op for op in all_ops if begin <= op.cycle < end]
    region_ids = {op.index for op in ops}
    scratch, _ = scratch_edges(all_ops)
    edges = {pair: lag for pair, lag in scratch.items() if set(pair) <= region_ids}
    # At the frozen frame boundaries each side has at least one tick of
    # separation, which covers all source cross-boundary scratch edge lags.
    for (a, b), lag in scratch.items():
        if (a in region_ids) != (b in region_ids):
            if lag not in (0, 1) or all_ops[a].cycle >= all_ops[b].cycle:
                raise ValueError("cross-boundary scratch edge is not implied by the fixed frame")
    memory = local_memory(tape, ops)
    counts = Counter(op.engine for op in ops)
    caps = {engine: (count + SLOT_LIMITS[engine] - 1) // SLOT_LIMITS[engine] for engine, count in counts.items()}
    region = Region(tape, ops, begin, end, edges, memory, caps)
    check_clocks(region, {op.index: op.cycle - begin for op in ops}, region.span)
    return region


def check_clocks(region, by_issue, span):
    if type(span) is not int or span <= 0 or set(by_issue) != {op.index for op in region.ops}:
        raise ValueError("missing regional clock or invalid span")
    if any(type(tick) is not int or not 0 <= tick < span for tick in by_issue.values()):
        raise ValueError("regional clock is outside the selected length")
    occupancy = Counter((op.engine, by_issue[op.index]) for op in region.ops)
    if any(count > SLOT_LIMITS[engine] for (engine, _), count in occupancy.items()):
        raise ValueError("regional engine capacity violated")
    if any(by_issue[a] + delay > by_issue[b] for (a, b), delay in region.edges.items()):
        raise ValueError("regional source-order constraint violated")


def splice(region, clocks, span):
    check_clocks(region, clocks, span)
    bundles = [{} for _ in range(span)]
    for op in region.ops:
        bundles[clocks[op.index]].setdefault(op.engine, []).append(op.slot)
    return region.tape[: region.begin] + bundles + region.tape[region.end :]


def build(regions, fixed, *, capacity="conditional"):
    if capacity not in {"cumulative", "common", "conditional", "affine"}:
        raise ValueError("unknown capacity formulation")
    horizon = max(region.span for region in regions)
    model = cp_model.CpModel()
    packed = model.new_bool_var("packed")
    common_floor = min(max(region.caps.values()) for region in regions) if capacity != "cumulative" else 1
    span = model.new_int_var(common_floor, horizon, "region_length")
    if capacity == "affine":
        original_floor, packed_floor = (max(region.caps.values()) for region in regions)
        model.add(span >= original_floor + (packed_floor - original_floor) * packed)
    intervals = defaultdict(list)
    starts = []
    for arm, (region, present) in enumerate(zip(regions, (~packed, packed), strict=True)):
        phase = {}
        if capacity == "conditional":
            model.add(span >= max(region.caps.values())).only_enforce_if(present)
        for op in region.ops:
            start = model.new_int_var(0, horizon - 1, f"clock_{arm}_{op.index}")
            box = model.new_optional_fixed_size_interval_var(start, 1, present, f"issue_{arm}_{op.index}")
            model.add(start < span).only_enforce_if(present)
            phase[op.index] = start
            intervals[op.engine].append(box)
            model.add_hint(start, op.cycle - region.begin)
        for (a, b), delay in sorted(region.edges.items()):
            model.add(phase[b] >= phase[a] + delay).only_enforce_if(present)
        starts.append(phase)
    for engine, boxes in sorted(intervals.items()):
        model.add_cumulative(boxes, [1] * len(boxes), SLOT_LIMITS[engine])
    if fixed is not None:
        model.add(packed == fixed)
    initial = 0 if fixed is None else fixed
    model.add_hint(packed, initial)
    model.add_hint(span, regions[initial].span)
    model.minimize(span)
    return model, packed, span, starts


def replay(tape):
    frames = [prove(tape, header) for header in (7, 8)]
    checked = [r for layout in (MemLayout(), ExtendedHeader()) for r in check_frame(tape, layout, [123, 9241])]
    if len(checked) != 4 or any(r["cycles"] != len(tape) for r in checked):
        raise ValueError("placed calendar and replayed cycle counts differ")
    return frames, checked


def configured_solver(budget):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.linearization_level = 2
    return solver


def solve(regions, fixed, budget):
    model, packed, span, starts = build(regions, fixed)
    solver = configured_solver(budget)
    status = solver.solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_proto.solution_info)
    row = {
        "arm": {0: "original", 1: "packed", None: "open"}[fixed],
        "status": solver.status_name(status),
        "bound": solver.best_objective_bound,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "model_sha256": sha256(str(model.proto).encode()).hexdigest(),
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        selected, length = int(solver.value(packed)), solver.value(span)
        if fixed is not None and fixed != selected:
            raise ValueError("solver changed the pinned alternative")
        clocks = {i: solver.value(start) for i, start in starts[selected].items()}
        tape = splice(regions[selected], clocks, length)
        frames, checks = replay(tape)
        row.update(
            {
                "selected": "packed" if selected else "original",
                "region_length": length,
                "full_cycles": len(tape),
                "tape_sha256": tape_key(tape),
                "frames": frames,
                "replays": checks,
                "selected_clocks": sorted(clocks.items()),
            }
        )
    return row


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--dtime", type=float, default=4.0)
    args = parser.parse_args()
    if not isfinite(args.dtime) or args.dtime <= 0:
        parser.error("expected a positive finite deterministic budget")
    original = json.loads(gzip.decompress(SOURCE.read_bytes()))
    scout, packed = calendar(original)
    witness = scout["witness"]
    if packed is None or not witness["packed_select"] or (len(original), len(packed)) != (887, 889):
        raise ValueError("expected the checked original 887 and packed 889 input pair")
    begin, stop_original, stop_packed = shared_frame(original, packed)
    regions = (
        lift_region(original, begin, stop_original),
        lift_region(packed, begin, stop_packed),
    )
    rows = {
        "source_sha256": scout["source_sha256"],
        "packed_source_sha256": witness["tape_sha256"],
        "fixed_prefix": begin,
        "fixed_suffix": len(original) - stop_original,
        "deterministic_budget_per_arm": args.dtime,
        "solver_settings": {"workers": 1, "seed": 0, "linearization_level": 2},
        "scope": "fixed physical operands and common outside frame; both-ABI may-alias order; fixed order of coissued overlapping stores",
        "alternatives": {
            name: {
                "source_region": [r.begin, r.end],
                "source_span": r.span,
                "issues": dict(Counter(op.engine for op in r.ops)),
                "engine_capacity_bounds": r.caps,
                "scratch_edges": len(r.scratch),
                "memory_edges": len(r.memory),
                "combined_edges": len(r.edges),
            }
            for name, r in zip(("original", "packed"), regions, strict=True)
        },
        "results": [solve(regions, mode, args.dtime) for mode in (0, 1, None)],
    }
    print(json.dumps(rows, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
