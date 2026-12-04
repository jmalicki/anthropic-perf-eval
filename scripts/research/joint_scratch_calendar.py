"""Choose scratch translations and exact issue times together for a fixed tape."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations, groupby
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE
from scripts.kernel_lift import CAP, NON_SHIFTABLE, Graph as PhysicalGraph
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import checked_layouts, instruction_digest, lift_source, verify_reference
from scripts.research.retiming_buckets import BucketModel, build_bucket_model
from scripts.research.retiming_price_certificate import Graph, issue_resources
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.research.scratch_window_release import required_edges
from scripts.research.shadow_scratch import _place_and_verify
from scripts.research.solver_budget import budget_stop
from scripts.reschedule_kernel import RetimingBackendError, _recover_shifted, emit, solve_retiming_model


Edge = tuple[int, int, int]


@dataclass(frozen=True)
class Version:
    offset: int
    born: int
    last: int
    writer: int | None
    readers: tuple[int, ...]


def scratch_versions(layout: ScratchLayout, source: PhysicalGraph, size: int) -> dict[int, list[Version]]:
    active = list(range(size))
    cursor = size
    readers = defaultdict(set)
    writers = {}
    for _, bundle in groupby(source.ops, key=lambda op: op.cycle):
        pending = {}
        for op in bundle:
            for word in op.reads:
                readers[active[word]].add(op.index)
            for word in op.writes:
                if layout.words[cursor] != word:
                    raise ValueError("scratch layout and physical writes disagree")
                pending[word] = cursor
                writers[cursor] = op.index
                cursor += 1
        for word, version in pending.items():
            active[word] = version
    if cursor != len(layout.words):
        raise ValueError("scratch layout and physical graph list different versions")
    by_root = defaultdict(list)
    for i, offset in layout.offsets.items():
        root = layout.root(i)
        by_root[root].append(
            Version(offset, layout.born[i], layout.last_read[i], writers.get(i), tuple(sorted(readers[i])))
        )
    return dict(by_root)


def precedences(earlier: Version, later: Version) -> Iterator[Edge]:
    if earlier.last >= later.born or later.writer is None:
        raise ValueError("scratch version order requires disjoint lifetimes")
    if earlier.writer is not None:
        yield earlier.writer, later.writer, 1
    for reader in earlier.readers:
        if reader != later.writer:
            yield reader, later.writer, 0


def fixed_word_lines(
    layout: ScratchLayout, versions: Mapping[int, Sequence[Version]], movable: set[int], size: int
) -> list[list[Version]]:
    lines: list[list[Version]] = [[] for _ in range(size)]
    for root, items in versions.items():
        if root not in movable:
            base = layout.components[root].origin
            for item in items:
                lines[base + item.offset].append(item)
    for line in lines:
        line.sort(key=lambda item: item.born)
    return lines


def against_fixed(
    footprint: Sequence[Version],
    base: int,
    lines: Sequence[Sequence[Version]],
    births: Sequence[Sequence[int]],
) -> tuple[Edge, ...] | None:
    edges = set()
    for item in footprint:
        address = base + item.offset
        line = lines[address]
        slot = bisect_left(births[address], item.born)
        if slot:
            earlier = line[slot - 1]
            if earlier.last >= item.born:
                return None
            edges.update(precedences(earlier, item))
        if slot < len(line):
            later = line[slot]
            if item.last >= later.born:
                return None
            edges.update(precedences(item, later))
    return tuple(sorted(edges))


def pair_edges(
    first: Sequence[Version], first_base: int, relative_second: Mapping[int, Sequence[Version]], second_base: int
) -> tuple[Edge, ...] | None:
    edges = set()
    for left in first:
        for right in relative_second.get(first_base + left.offset - second_base, ()):
            before, after = (left, right) if left.born < right.born else (right, left)
            if before.last >= after.born:
                return None
            edges.update(precedences(before, after))
    return tuple(sorted(edges))


@dataclass
class JointModel:
    calendar: BucketModel
    layout: ScratchLayout
    choices: dict[int, dict[int, cp_model.IntVar]]
    horizon: int

    def assignment(self, solver: cp_model.CpSolver) -> tuple[dict[int, int], list[int]]:
        bases = {root: component.origin for root, component in self.layout.components.items()}
        for root, options in self.choices.items():
            bases[root] = next(base for base, marker in options.items() if solver.boolean_value(marker))
        group_clocks = self.calendar.assignment(solver)
        return bases, [group_clocks[group] for group in self.calendar.groups.group]


def issue_graph(source: PhysicalGraph, edges: Mapping[tuple[int, int], int]) -> Graph:
    demand, capacity = issue_resources(((op.engine, op.slot) for op in source.ops), CAP, True)
    incoming: list[list[tuple[int, int]]] = [[] for _ in source.ops]
    for (a, b), lag in edges.items():
        incoming[b].append((a, lag))
    return Graph([op.cycle for op in source.ops], demand, incoming, capacity, project_valu_shift=True)


def build_joint(
    source: PhysicalGraph,
    layout: ScratchLayout,
    roots: Sequence[int],
    horizon: int,
    *,
    advance: int,
    delay: int,
    max_bases: int,
    hint: Sequence[int],
) -> JointModel:
    if (
        horizon < 1
        or min(advance, delay) < 0
        or max_bases < 1
        or len(hint) != len(source.ops)
        or any(type(clock) is not int or clock < 0 for clock in hint)
        or len(set(roots)) != len(roots)
    ):
        raise ValueError("invalid retiming scope, scratch candidate count, or clock hint")
    versions = scratch_versions(layout, source, SCRATCH_SIZE)
    for root in roots:
        if root not in versions or any(item.writer is None for item in versions[root]):
            raise ValueError("move only components with written versions")
    lines = fixed_word_lines(layout, versions, set(roots), SCRATCH_SIZE)
    births = [[item.born for item in line] for line in lines]
    hard = required_edges(source, layout)
    for line in lines:
        for earlier, later in zip(line, line[1:]):
            for a, b, lag in precedences(earlier, later):
                hard[a, b] = max(lag, hard.get((a, b), 0))

    graph = issue_graph(source, hard)
    calendar = build_bucket_model(
        graph, horizon, range(horizon), advance=advance, delay=delay, count_interchangeable=False
    )
    choices: dict[int, dict[int, cp_model.IntVar]] = {}
    if calendar.empty_domains:
        return JointModel(calendar, layout, choices, horizon)

    model, groups = calendar.model, calendar.groups
    lower, upper = calendar.lower, calendar.upper
    times = [
        hi - sum(calendar.thresholds[i, t] for t in cuts)
        for i, (hi, cuts) in enumerate(zip(upper, calendar.cuts_by_group, strict=True))
    ]

    def feasible_arcs(edges: Sequence[Edge]):
        return all(lower[groups.group[a]] + lag <= upper[groups.group[b]] for a, b, lag in edges)

    def conditional_arcs(edges: Sequence[Edge], *markers: cp_model.IntVar):
        necessary = set()
        for a, b, lag in edges:
            x, y = groups.group[a], groups.group[b]
            if (x != y or lag) and upper[x] + lag > lower[y]:
                necessary.add((x, y, lag))
        for x, y, lag in sorted(necessary):
            model.add(times[x] + lag <= times[y]).only_enforce_if(*markers)

    for root in roots:
        component = layout.components[root]
        fingerprint = versions[root]
        ranked = []
        for base in range(SCRATCH_SIZE - component.width + 1):
            edges = against_fixed(fingerprint, base, lines, births)
            if edges is None or not feasible_arcs(edges):
                continue
            risk = sum(max(0, hint[a] + lag - hint[b]) for a, b, lag in edges)
            ranked.append((risk, abs(base - component.origin), base, edges))
        options = sorted(ranked)[:max_bases]
        home = next((row for row in ranked if row[2] == component.origin), None)
        if home is not None and home not in options:
            options = [*options[: max_bases - 1], home]
        choices[root] = {}
        for _, _, base, edges in options:
            marker = choices[root][base] = model.new_bool_var("")
            conditional_arcs(edges, marker)
            model.add_hint(marker, base == component.origin)
        model.add_exactly_one(choices[root].values())

    for left, right in combinations(roots, 2):
        right_versions = defaultdict(list)
        for item in versions[right]:
            right_versions[item.offset].append(item)
        for left_base, left_choice in choices[left].items():
            for right_base, right_choice in choices[right].items():
                edges = pair_edges(versions[left], left_base, right_versions, right_base)
                if edges is None or not feasible_arcs(edges):
                    model.add_bool_or([~left_choice, ~right_choice])
                else:
                    conditional_arcs(edges, left_choice, right_choice)
    for (job, tick), cutoff in calendar.thresholds.items():
        model.add_hint(cutoff, hint[groups.members[job][0]] <= tick)

    return JointModel(calendar, layout, choices, horizon)


def materialize(tape, source: PhysicalGraph, model: JointModel, bases: dict[int, int], clocks: list[int]):
    if len(clocks) != len(source.ops) or any(type(tick) is not int or not 0 <= tick < model.horizon for tick in clocks):
        raise ValueError("expected one in-horizon integer time per original issue")
    recolored, physical, checked = _place_and_verify(
        tape["instrs"], source, checked_layouts(tape), model.layout.lower(bases), clocks
    )
    if physical.memory != source.memory:
        raise ValueError("scratch choices changed the original memory dependency graph")
    shiftable = {i for i, op in enumerate(physical.ops) if op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE}
    shifted = _recover_shifted(physical, clocks, shiftable)
    emitted = emit(physical, clocks, shifted, preserve_empty_ticks=True)
    if len(emitted) != max(clocks, default=-1) + 1:
        raise ValueError("emission changed the solved calendar length")
    output = tape | {"instrs": emitted}
    if "physical_postpass" in output:
        output["parent_physical_postpass"] = output.pop("physical_postpass")
    verify_reference(output, tape)
    return output, {"checked_scratch_reads": checked, "shifted_vectors": len(shifted), "recolored": recolored}


def solve_joint(joint: JointModel, budget: float, backstop: float):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = backstop
    try:
        solver, status, attempts = solve_retiming_model(joint.calendar.model, solver, True)
    except RetimingBackendError as error:
        return {"status": "ERROR", "attempts": error.attempts}, None
    status_name = solver.status_name(status)
    used = solver.response_proto.deterministic_time
    report = {
        "status": status_name,
        "deterministic_time": used,
        "branches": solver.num_branches,
        "stop": budget_stop(status_name, used, budget, solver.wall_time, backstop),
        "attempts": attempts,
    }
    assignment = joint.assignment(solver) if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None
    return report, assignment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--advance", type=int, required=True)
    parser.add_argument("--delay", type=int, required=True)
    parser.add_argument("--component", type=int, nargs="+", default=[], help="movable scratch component root IDs")
    parser.add_argument("--bases", type=int, default=10, help="maximum candidate bases per movable component")
    parser.add_argument("--hint", type=Path, help="optional JSON array of clock proposals in input issue order")
    parser.add_argument("--dtime", type=float, required=True)
    parser.add_argument("--backstop", type=float, default=300)
    parser.add_argument("--out", type=Path, required=True, help="new output tape, written only after validation")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("output already exists")
    if any(not math.isfinite(limit) or limit <= 0 for limit in (args.dtime, args.backstop)):
        parser.error("deterministic budget and backstop must be finite and positive")
    tape = read_json(args.tape)
    _, source = lift_source(tape)
    layout = ScratchLayout(tape["instrs"], SCRATCH_SIZE)
    hint = read_json(args.hint) if args.hint else [op.cycle for op in source.ops]
    joint = build_joint(
        source,
        layout,
        args.component,
        args.horizon,
        advance=args.advance,
        delay=args.delay,
        max_bases=args.bases,
        hint=hint,
    )
    report, assignment = solve_joint(joint, args.dtime, args.backstop)
    print(
        json.dumps(
            report
            | {
                "source_sha256": instruction_digest(tape["instrs"]),
                "horizon": args.horizon,
                "outer": [args.advance, args.delay],
                "dtime_requested": args.dtime,
                "bases": {root: list(row) for root, row in joint.choices.items()},
                "variables": len(joint.calendar.model.proto.variables),
                "constraints": len(joint.calendar.model.proto.constraints),
            }
        ),
        flush=True,
    )
    if assignment is not None:
        bases, clocks = assignment
        output, checks = materialize(tape, source, joint, bases, clocks)
        checks.pop("recolored")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.out.parent) as temporary:
            json.dump(output, temporary, separators=(",", ":"))
            temporary.write("\n")
            temporary.flush()
            os.link(temporary.name, args.out)
        moved = {root: base for root, base in bases.items() if base != layout.components[root].origin}
        print(json.dumps(checks | {"output_sha256": instruction_digest(output["instrs"]), "moved": moved}))


if __name__ == "__main__":
    main()
