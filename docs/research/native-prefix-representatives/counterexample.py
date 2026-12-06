"""Replay earlier scratch starts without moving any actual issue clock."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from census import NATIVE
from compact_service import make_compact
from endpoint import read_model, require, resource_issues, tighten
from prefix import task_list
from scripts.research.cpsat_schedule_crossover import enabled, verify_assignment

MOVED = (884, 956, 1168, 885, 1170, 883, 886)


def shifted_scratch_start(source, values, names, group):
    start = names[f"shifted_dest_start_{group}"]
    shift = names[f"shift_{group}"]
    require(values[shift] == 1 and values[start] >= 14, "expected a late shifted write")
    require(
        all(values[names[f"alu_c{group}_{lane}"]] >= 14 for lane in range(8)),
        "the witness must leave all actual issues of this group after the prefix",
    )
    (row,) = [
        row
        for row in source.constraints
        if row.name.startswith("scratch_live_size_") and row.HasField("linear") and start in row.linear.vars
    ]
    terms = dict(zip(row.linear.vars, row.linear.coeffs, strict=True))
    (size,) = [i for i in terms if source.variables[i].name.startswith("live_size_")]
    require(
        terms[start] == terms[size] == 1 and row.linear.domain[0] == row.linear.domain[-1], "expected a size equality"
    )
    before = values[start]
    values[start] = 13
    values[size] += before - 13
    return start, before, size


def probe_one_lane(source):
    """Probe one late lane with all other physical issue clocks held fixed."""
    _, _, bounds, ordinary, guarded, conditional = tighten(source)
    issues = resource_issues(source, bounds, conditional)
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    values = [hint.get(i, var.domain[0]) for i, var in enumerate(source.variables)]
    physical = {clock for _, clock, literal in task_list(source) if literal is None or enabled([literal], values)}
    groups = defaultdict(list)
    for issue in issues:
        if issue.resource == "cumul_alu" and issue.guard is not None and enabled([issue.guard], values):
            groups[issue.guard].append(issue)
    lower = []
    for group in groups.values():
        if (
            len(group) != 8
            or min(values[issue.start] for issue in group) < 14
            or not any(issue.release < 14 for issue in group)
        ):
            continue
        for issue in group:
            arms = guarded.get(issue.start, {})
            sources = set(ordinary.get(issue.start, ()))
            for literal, arcs in arms.items():
                if enabled([literal], values):
                    sources.update(arcs)
            # Never rely on a scratch start, a completion proxy, or the
            # lane's old clock itself to rule out a physical one-lane move.
            lower.append(
                max(
                    (values[node] + lag for node, lag in sources if node != issue.start and node in physical),
                    default=0,
                )
            )
    return {
        "eligible_shift_groups": len(lower) // 8,
        "lanes_tested": len(lower),
        "lanes_ready_before_14_with_other_physical_clocks_fixed": sum(value < 14 for value in lower),
        "minimum_proved_predecessor_bound": min(lower),
    }


def reproduce(raw, exact_wire, receipt):
    source = pb.CpModelProto.FromString(raw)
    exact = pb.CpModelProto.FromString(exact_wire)
    first_write, _ = make_compact(raw, exact_wire, receipt, form="first-write")
    earliest, _ = make_compact(raw, exact_wire, receipt, form="earliest")
    names = [
        "prefix_core_work_14",
        "optimistic_prefix_core_work_14",
        "earliest_prefix_core_work_14",
    ]
    out = {}
    for model, name in zip((exact, first_write, earliest), names, strict=True):
        by_name = {v.name: i for i, v in enumerate(model.variables) if v.name}
        hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
        values = [hint.get(i, v.domain[0]) for i, v in enumerate(model.variables)]
        (prefix,) = [i for i, v in enumerate(model.variables) if v.name == name]
        start_work = values[prefix]
        changes = []
        for group in MOVED:
            start, old, size = shifted_scratch_start(source, values, by_name, group)
            changes.append(
                {
                    "op_index": group,
                    "first_write_from": old,
                    "first_write_to": 13,
                    "scratch_size": model.variables[size].name,
                }
            )
            if model is first_write:
                event = by_name[f"prefix_clock_{start}_lt_14"]
                require(values[event] == 0, "expected an old late representative")
                values[event] = 1
                values[prefix] += 8
        verify_assignment(model, values)
        out[name] = {"old_work": start_work, "new_work": values[prefix], "makespan": values[model.objective.vars[0]]}
    require(out[names[0]]["new_work"] == out[names[2]]["new_work"] == 638, "actual early count changed")
    require(out[names[1]]["new_work"] == 694, "expected 56 lanes of first-write overcount")
    return {
        "scope": "883, no original issue or mode changes",
        "moved": changes,
        "work": out,
        "one_lane_probe": probe_one_lane(source),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("exact_service", type=Path)
    args = parser.parse_args()
    receipt = json.loads((NATIVE / "prefix-service-receipt.json").read_text())
    print(json.dumps(reproduce(read_model(args.source), read_model(args.exact_service), receipt), indent=2))


if __name__ == "__main__":
    main()
