"""Bound and materialize the full-batch eight-round donor with movable scratch."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import replace
import json
import math
from pathlib import Path
from types import SimpleNamespace

from problem import SCRATCH_SIZE
from scripts.kernel_lift import CAP, Graph, asap, check_schedule, condense, heights, scratch_edges, simulator_cycles
from scripts.reduced_ladder import tape_sha
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.fixed_instruction_control import check_identity
from scripts.research.frame_provenance import HEADER, INDEX_START, VALUES_START, bundle_effect, commit, entry_state
from scripts.research.prefix_slice import check, counts, find_live_outs, slice_prefix, with_stores
from scripts.research.scratch_version_layout import ScratchLayout, allocate
from scripts.research.scratch_window_release import required_edges
from scripts.research.shadow_scratch import _alternate_lifetimes, _logical_operands
from scripts.research.solver_budget import budget_stop
from scripts.reschedule_kernel import capacity_window_floor, cpsat, emit, greedy
from verification.memory_alias import MemLayout, SymbolicKernel, trace_memory


class ConservativeMemory(SymbolicKernel):
    """Keep unresolved aliases without running Z3."""

    def _relation(self, a: int, b: int) -> str:
        if a == b:
            return "must"
        left, right = self.vsets.get(a), self.vsets.get(b)
        if left is not None and right is not None and left.isdisjoint(right):
            return "never"
        return "may"


def concrete_edges(code, ops, layout, seeds):
    """Reconstruct conflicting accesses that occur on the listed frozen inputs."""
    edges = {}
    for seed in seeds:
        touched, _, _ = trace_memory(code, seed, layout)
        events = defaultdict(list)
        for (kind, words), op in zip(touched, ops, strict=True):
            if kind:
                events[op.cycle].append((kind, words, op.index))
        readers = defaultdict(set)
        writers = {}
        for bundle in events.values():
            for kind, words, issue in bundle:
                if kind == "load":
                    for word in words:
                        if word in writers:
                            edges[writers[word], issue] = 1
                        readers[word].add(issue)
            for kind, words, issue in bundle:
                if kind == "store":
                    for word in words:
                        if word in writers:
                            edges.setdefault((writers[word], issue), 0)
                        for reader in readers.pop(word, ()):
                            edges.setdefault((reader, issue), 0)
                        writers[word] = issue
    return edges


def finite_memory_edges(code, ops, layout):
    """Build memory order from finite word footprints under the frozen header."""
    if tuple(layout.header()) != HEADER:
        raise ValueError("finite address replay requires the pinned frozen donor layout")
    scratch, memory = entry_state(range(INDEX_START, VALUES_START))
    memory_ops = defaultdict(list)
    for op in ops:
        if op.engine in ("load", "store") and op.slot[0] != "const":
            memory_ops[op.cycle].append(op)
    edges = {}
    readers = defaultdict(set)
    writers = {}
    for tick, bundle in enumerate(code):
        pending = []
        for op in memory_ops[tick]:
            event = bundle_effect({op.engine: [op.slot]}, scratch, memory, tick=tick)
            if op.engine == "load":
                for word in event.reads:
                    if word in writers:
                        edges[writers[word], op.index] = 1
                    readers[word].add(op.index)
            else:
                if event.stores != event.definite:
                    raise ValueError("expected fixed STORE footprints")
                pending.append((op.index, event.stores))
        for issue, words in pending:
            for word in words:
                if word in writers:
                    edges.setdefault((writers[word], issue), 0)
                for reader in readers.pop(word, ()):
                    edges.setdefault((reader, issue), 0)
                writers[word] = issue
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    return edges


def renamed_graph(ops, layout, memory):
    scratch, raw = scratch_edges(ops)
    edges = dict(memory)
    for edge in raw:
        edges[edge] = max(edges.get(edge, 0), scratch[edge])
    graph = Graph(ops, edges, len(memory), raw, memory, layout)
    if failures := check_schedule(graph, [op.cycle for op in ops]):
        raise ValueError(f"original tape violates model: {failures[:3]}")
    return graph


def floor(graph):
    groups = condense(graph)
    head, tail = asap(graph, groups), heights(graph, groups)
    return {
        "edges": len(graph.edges),
        "critical_path": max(h + t for h, t in zip(head, tail, strict=True)),
        "capacity": capacity_window_floor(graph, head, tail, set()),
    }


def propagate_releases(groups, first):
    for group in groups.order:
        first_member = groups.members[group][0]
        first[first_member] = max(
            max(first[i] for i in groups.members[group]),
            max((first[groups.members[p][0]] + lag for p, lag in groups.preds[group]), default=0),
        )
        for i in groups.members[group]:
            first[i] = first[first_member]


def flow_tail_cut(graph):
    """Replay the 468-tick FLOW-to-LOAD capacity contradiction."""
    horizon, flow_end = 468, 403
    groups = condense(graph)
    first = asap(graph, groups)
    last = [horizon - tail for tail in heights(graph, groups)]
    flow = [op.index for op in graph.ops if op.engine == "flow"]
    loads = [op.index for op in graph.ops if op.engine == "load"]
    mandatory = [i for i in flow if last[i] <= flow_end]
    if len(mandatory) != flow_end:
        raise ValueError("expected one spare issue in the FLOW prefix")
    optional = [i for i in flow if first[i] <= flow_end < last[i]]
    if not optional:
        raise ValueError("expected FLOW issues eligible for the spare slot")
    # One case admits each possible early FLOW. The case admitting no early
    # optional FLOW is a subset of every case below.
    cases = []
    for exception in optional:
        release = first.copy()
        for i in optional:
            if i != exception:
                release[i] = flow_end + 1
        propagate_releases(groups, release)
        for start, end in ((406, 409), (453, 456)):
            demand = sum(release[i] >= start and last[i] <= end for i in loads)
            capacity = (end - start + 1) * CAP["load"]
            if demand > capacity:
                cases.append(
                    {"early_flow": exception, "load_window": [start, end], "demand": demand, "capacity": capacity}
                )
                break
        else:
            raise ValueError(f"no LOAD overload for possible early FLOW issue {exception}")
    return {
        "excluded_horizon": horizon,
        "flow_prefix_last_tick": flow_end,
        "mandatory_flow": len(mandatory),
        "cases": cases,
    }


def engine_cone_windows(graph, groups, head, tail, horizon):
    """Tighten clocks by charging distinct strict ancestors or descendants per port."""
    if any(len(members) != 1 for members in groups.members):
        raise ValueError("expected singleton clock groups for the cone windows")
    issue = [members[0] for members in groups.members]
    masks = {engine: sum(1 << op.index for op in graph.ops if op.engine == engine) for engine in CAP}

    def tighten(order, arcs, seed):
        clocks = list(seed)
        weak = [0] * graph.n
        strict = [0] * graph.n
        for group in order:
            i = issue[group]
            for neighbor, lag in arcs[group]:
                j = issue[neighbor]
                ancestors = weak[j] | (1 << j)
                weak[i] |= ancestors
                strict[i] |= ancestors if lag else strict[j]
                clocks[i] = max(clocks[i], clocks[j] + lag)
            for engine, cap in CAP.items():
                count = (strict[i] & masks[engine]).bit_count()
                clocks[i] = max(clocks[i], (count + cap - 1) // cap)
        return clocks

    first = tighten(groups.order, groups.preds, head)
    end_distance = tighten(reversed(groups.order), groups.succs, [height - 1 for height in tail])
    return first, [horizon - 1 - distance for distance in end_distance]


def relaxation(graph, horizon, budget, *, capacity_cones=False):
    """A necessary fixed-engine calendar with no scratch allocation constraints."""
    from ortools.sat.python import cp_model

    groups = condense(graph)
    first, height = asap(graph, groups), heights(graph, groups)
    last = [horizon - tail for tail in height]
    wall_backstop = 120.0
    if capacity_cones:
        first, last = engine_cone_windows(graph, groups, first, height, horizon)
        wall_backstop = 180.0
    if any(a > b for a, b in zip(first, last, strict=True)):
        return {"status": "EMPTY_WINDOW", "deterministic_time": 0.0, "horizon": horizon}
    model = cp_model.CpModel()
    clocks = [model.new_int_var(a, b, "") for a, b in zip(first, last, strict=True)]
    for (a, b), lag in sorted(graph.edges.items()):
        if last[a] + lag > first[b]:
            model.add(clocks[a] + lag <= clocks[b])
    for engine, cap in CAP.items():
        issues = [model.new_fixed_size_interval_var(clocks[op.index], 1, "") for op in graph.ops if op.engine == engine]
        if cap == 1:
            model.add_no_overlap(issues)
        else:
            model.add_cumulative(issues, [1] * len(issues), cap)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = wall_backstop
    if capacity_cones:
        solver.parameters.use_timetable_edge_finding_in_cumulative = True
        solver.parameters.use_overload_checker_in_cumulative = True
        solver.parameters.use_hard_precedences_in_cumulative = True
        solver.parameters.use_dynamic_precedence_in_disjunctive = True
    status = solver.solve(model)
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        if failures := check_schedule(graph, [solver.value(clock) for clock in clocks]):
            raise ValueError(f"invalid relaxation calendar: {failures[:3]}")
    return {
        "status": solver.status_name(status),
        "stop": budget_stop(
            solver.status_name(status),
            solver.response_proto.deterministic_time,
            budget,
            solver.wall_time,
            wall_backstop,
        ),
        "deterministic_time": solver.response_proto.deterministic_time,
        "horizon": horizon,
        "issue_tick_choices": sum(b - a + 1 for a, b in zip(first, last, strict=True)),
    }


def materialize(code, graph, *, clocks=None):
    """Allocate only the new lifetimes, then compare the reaching lane for every operand."""
    scratch = ScratchLayout(code, SCRATCH_SIZE)
    # This constructor chooses to keep version order within each tied component.
    # That restriction is useful for finding a witness and is absent from the lower bound.
    required = replace(graph, edges=required_edges(graph, scratch))
    if clocks is None:
        clocks = greedy(required, "height-late")
    if len(clocks) != graph.n or any(type(tick) is not int or tick < 0 for tick in clocks):
        raise ValueError("expected one nonnegative integer clock per source issue")
    if failures := check_schedule(required, clocks):
        raise ValueError(f"invalid conservative calendar: {failures[:3]}")
    births, lasts = _alternate_lifetimes(scratch, graph.ops, clocks, SCRATCH_SIZE)
    components = {root: replace(value, spans={}) for root, value in scratch.components.items()}
    pressure = [0] * (2 * max(clocks) + 3)
    for version, offset in scratch.offsets.items():
        start, stop = births[version], lasts[version] + 1
        pressure[start] += 1
        pressure[stop] -= 1
        spans = components[scratch.root(version)].spans
        mask = (1 << stop) - (1 << start)
        existing = spans.get(offset, 0)
        if existing & mask:
            raise ValueError("tied component has overlapping versions at the new clocks")
        spans[offset] = existing | mask
    bases = allocate(SimpleNamespace(components=components), SCRATCH_SIZE, repack_one=True)
    ops = checked_ops({"instrs": scratch.lower(bases)})
    reordered = sorted((replace(op, cycle=clocks[op.index]) for op in ops), key=lambda op: (op.cycle, op.index))
    expected = _logical_operands(graph.ops, SCRATCH_SIZE)
    if _logical_operands(reordered, SCRATCH_SIZE) != expected:
        raise ValueError("reallocation changed a reaching scratch operand")
    # emit preserves source slot order within each engine when clocks coincide.
    physical = emit(replace(graph, ops=ops), clocks)
    live = peak = 0
    for change in pressure:
        live += change
        peak = max(live, peak)
    return physical, {
        "peak_live_words": peak,
        "components": len(components),
        "checked_word_reads": sum(map(len, expected.values())),
    }


def fixed_graph(code, layout):
    ops = checked_ops({"instrs": code})
    graph = renamed_graph(ops, layout, finite_memory_edges(code, ops, layout))
    physical, _ = scratch_edges(graph.ops)
    edges = graph.edges | {edge: max(lag, graph.edges.get(edge, 0)) for edge, lag in physical.items()}
    return replace(graph, edges=edges)


def retime_fixed(code, graph, budget):
    original = [op.cycle for op in graph.ops]
    schedule, shifted, info = cpsat(graph, original, budget, 120.0, workers=1, valu_shift=False, log=False, seed=0)
    fields = ("status", "stop", "deterministic_time", "bound")
    report = {
        "incumbent_cycles": simulator_cycles(code),
        **{key: info[key] for key in fields if key in info},
    }
    if schedule is None:
        return report, code
    if shifted or check_schedule(graph, schedule):
        raise ValueError("invalid fixed-scratch CP result")
    result = emit(graph, schedule)
    check_identity(code, result)
    return report | {"returned_cycles": simulator_cycles(result)}, result


def study(tape, *, target, budget, fixed_budget):
    roots, restore = find_live_outs(tape, 32, 8)
    kept, _ = slice_prefix(tape, roots)
    code = with_stores(tape, kept, roots, 32, restore)
    source_sha = tape_sha({"instrs": code})
    if source_sha != "182fdf7b12eb0d334e19d469f24b51110eebd4a16ba14fbad77217d9f7771225":
        raise ValueError("output adapter differs from the pinned 864 donor R8 closure")
    layout = MemLayout.from_metadata(tape)
    ops = checked_ops({"instrs": code})
    memory = concrete_edges(code, ops, layout, (123, 9241))
    necessary = renamed_graph(ops, layout, memory)
    report = {
        "round_prefix": {"input_header_rounds": layout.rounds, "output_after_rounds": 8, "output_items": 256},
        "source_sha256": source_sha,
        "issues": counts(code),
        "raw_only": floor(renamed_graph(ops, layout, {})),
        "raw_and_observed_memory": floor(necessary),
    }
    symbolic = ConservativeMemory(code, layout).run()
    graph = renamed_graph(ops, layout, symbolic.mem_edges)
    report["raw_and_symbolic_memory"] = floor(graph)
    report["symbolic_flow_tail_cut"] = flow_tail_cut(graph)
    finite = finite_memory_edges(code, ops, layout)
    if any(finite.get(edge, -1) < lag for edge, lag in memory.items()):
        raise ValueError("finite memory model missed an observed conflict")
    graph = renamed_graph(ops, layout, finite)
    report["raw_and_finite_memory"] = floor(graph)
    physical, placement = materialize(code, graph)
    report["allocated"] = placement | {
        "cycles": simulator_cycles(physical),
        "memory_edges": len(graph.memory),
        "sha256": tape_sha({"instrs": physical}),
    }
    fixed = fixed_graph(physical, layout)
    report["fixed_allocation_model"] = floor(fixed)
    if fixed_budget:
        report["fixed_after_allocation"], physical = retime_fixed(physical, fixed, fixed_budget)
    seeds = range(20_000, 20_064)
    for seed in seeds:
        _, before, _ = trace_memory(code, seed, layout)
        _, after, _ = trace_memory(physical, seed, layout)
        if before.mem != after.mem:
            raise ValueError(f"renamed tape changed final memory on {seed}")
    check(tape, physical, 32, 8, seeds)
    report["verified_output"] = {"cycles": simulator_cycles(physical), "sha256": tape_sha({"instrs": physical})}
    if budget:
        report["free_scratch_finite_order_relaxation"] = relaxation(graph, target, budget)
    return report, physical


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("donor", type=Path)
    parser.add_argument("--target", type=int, default=468)
    parser.add_argument("--deterministic-time", type=float, default=0)
    parser.add_argument("--fixed-deterministic-time", type=float, default=0)
    parser.add_argument("--out", type=Path, help="write an R8 prefix tape for the original R16 input header")
    args = parser.parse_args()
    if args.target < 1 or any(
        not math.isfinite(x) or x < 0 for x in (args.deterministic_time, args.fixed_deterministic_time)
    ):
        parser.error("target must be positive and deterministic budgets must be finite and nonnegative")
    tape = json.loads(args.donor.read_bytes())
    report, physical = study(
        tape, target=args.target, budget=args.deterministic_time, fixed_budget=args.fixed_deterministic_time
    )
    if args.out:
        with args.out.open("x") as stream:
            json.dump(
                tape | {"instrs": physical, "round_prefix": report["round_prefix"]}, stream, separators=(",", ":")
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
