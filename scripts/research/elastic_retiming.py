"""Search exact fixed-tape calendars with a solver-selected release envelope."""

from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
from collections.abc import Sequence
import argparse
import gzip
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import math
import os

from ortools.sat.python import cp_model

from scripts.kernel_lift import CAP, NON_SHIFTABLE, Condensed, Graph as PhysicalGraph
from scripts.research.retiming_price_certificate import Certificate, Graph, collapse, integer, issue_resources
from scripts.research.solver_budget import budget_stop


@dataclass
class ElasticModel:
    model: cp_model.CpModel
    groups: Condensed
    source: list[int]
    lower: list[int]
    upper: list[int]
    starts: list[cp_model.IntVar]
    inner: tuple[int, int] | None
    release_limit: int | None

    def departures(self, clocks: Sequence[int]) -> tuple[int, int]:
        if self.inner is None:
            return 0, 0
        advance, delay = self.inner
        return (
            sum(tick < seed - advance for tick, seed in zip(clocks, self.source, strict=True)),
            sum(tick > seed + delay for tick, seed in zip(clocks, self.source, strict=True)),
        )


def ready_hint(groups, lower, upper, proposed):
    """Snap a hint into the precedence domains without fixing any issue."""
    clocks = list(lower)
    for i in groups.order:
        ready = max((clocks[j] + lag for j, lag in groups.preds[i]), default=lower[i])
        clocks[i] = max(lower[i], ready, min(upper[i], proposed[i]))
    return clocks


def live_precedence(groups: Condensed, lower: Sequence[int], upper: Sequence[int]):
    """Omit edges implied by hard windows before adding solver rows."""
    for destination, parents in enumerate(groups.preds):
        for source, lag in parents:
            if upper[source] + lag > lower[destination]:
                yield source, destination, lag


def build_elastic(
    graph: Graph,
    horizon: int,
    *,
    outer: tuple[int, int],
    inner: tuple[int, int] | None = None,
    release_limit: int | None = None,
    hint: Sequence[int] | None = None,
    all_edges: bool = False,
) -> ElasticModel:
    """Hard asymmetric outer windows and optional collective inner departures."""
    integer(horizon, "horizon", 1)
    for movement in outer:
        integer(movement, "outer movement")
    if inner is not None:
        for movement, outer_movement in zip(inner, outer, strict=True):
            if integer(movement, "inner movement") > outer_movement:
                raise ValueError("inner movement must be inside the outer movement cap")
    if release_limit is not None:
        integer(release_limit, "release limit")
        if inner is None:
            raise ValueError("release limit requires inner movement")
    if hint is not None and (len(hint) != len(graph.cycles) or any(type(t) is not int or t < 0 for t in hint)):
        raise ValueError("hint must give one nonnegative integer tick per operation")

    bounds = Certificate(horizon, *outer, (), project_valu_shift=graph.project_valu_shift)
    groups, lower, upper, demand = collapse(graph, bounds)
    model = cp_model.CpModel()
    source = [graph.cycles[members[0]] for members in groups.members]
    result = ElasticModel(model, groups, source, lower, upper, [], inner, release_limit)
    if any(graph.cycles[i] != source[group] for i, group in enumerate(groups.group)):
        raise ValueError("co-issue groups require a common source tick")
    if any(lo > hi for lo, hi in zip(lower, upper, strict=True)):
        model.add_bool_or([])
        return result

    starts = [model.new_int_var(lo, hi, "") for lo, hi in zip(lower, upper, strict=True)]
    result.starts = starts
    intervals = [model.new_fixed_size_interval_var(start, 1, "") for start in starts]
    if all_edges:
        edges = (
            (source, destination, lag) for destination, parents in enumerate(groups.preds) for source, lag in parents
        )
    else:
        edges = live_precedence(groups, lower, upper)
    for source_group, destination, lag in edges:
        model.add(starts[destination] >= starts[source_group] + lag)

    for engine, cap in graph.capacities.items():
        tasks = [(interval, row[engine]) for interval, row in zip(intervals, demand, strict=True) if engine in row]
        if tasks:
            windows, weights = zip(*tasks, strict=True)
            model.add_cumulative(windows, weights, cap)

    proposed = source if hint is None else [hint[members[0]] for members in groups.members]
    hint_clocks = ready_hint(groups, lower, upper, proposed)
    for start, tick in zip(starts, hint_clocks, strict=True):
        model.add_hint(start, tick)

    if inner is not None:
        advance, delay = inner
        released = []
        always_released = 0
        for i, seed in enumerate(source):
            first, last = seed - advance, seed + delay
            if upper[i] < first or lower[i] > last:
                always_released += 1
                continue
            if lower[i] < first:
                early = model.new_bool_var("")
                model.add(starts[i] < first).only_enforce_if(early)
                model.add(starts[i] >= first).only_enforce_if(~early)
                model.add_hint(early, hint_clocks[i] < first)
                released.append(early)
            if upper[i] > last:
                late = model.new_bool_var("")
                model.add(starts[i] > last).only_enforce_if(late)
                model.add(starts[i] <= last).only_enforce_if(~late)
                model.add_hint(late, hint_clocks[i] > last)
                released.append(late)
        cost = sum(released) + always_released
        if release_limit is not None:
            model.add(cost <= release_limit)
        model.minimize(cost)
    return result


def checked_clocks(graph: Graph, model: ElasticModel, group_clocks: list[int]) -> list[int]:
    if any(lo > t or t > hi for t, lo, hi in zip(group_clocks, model.lower, model.upper, strict=True)):
        raise ValueError("calendar violates the propagated domains")
    clocks = [group_clocks[group] for group in model.groups.group]
    early, late = model.departures(group_clocks)
    if model.release_limit is not None and early + late > model.release_limit:
        raise ValueError("calendar violates the departure budget")
    issues = Counter()
    for job, (tick, parents, row) in enumerate(zip(clocks, graph.predecessors, graph.demand, strict=True)):
        if any(clocks[parent] + lag > tick for parent, lag in parents):
            raise ValueError(f"calendar violates precedence at operation {job}")
        for engine, count in row.items():
            issues[tick, engine] += count
    if any(used > graph.capacities[engine] for (_, engine), used in issues.items()):
        raise ValueError("calendar violates projected machine capacity")
    return clocks


def solve_elastic(
    graph: Graph, model: ElasticModel, deterministic_time: float, wall_backstop: float, *, first: bool = False
):
    if not all(math.isfinite(limit) and limit > 0 for limit in (deterministic_time, wall_backstop)):
        raise ValueError("solver budgets must be positive and finite")
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = deterministic_time
    solver.parameters.max_time_in_seconds = wall_backstop
    solver.parameters.stop_after_first_solution = first
    status = solver.solve(model.model)
    name = solver.status_name(status)
    used = solver.response_proto.deterministic_time
    record = {
        "status": name,
        "deterministic_time": used,
        "stop": budget_stop(name, used, deterministic_time, solver.wall_time, wall_backstop),
        "variables": len(model.model.proto.variables),
        "constraints": len(model.model.proto.constraints),
        "branches": solver.num_branches,
        "movable_groups": sum(lo < hi for lo, hi in zip(model.lower, model.upper, strict=True)),
    }
    if model.inner is not None and status in (cp_model.UNKNOWN, cp_model.OPTIMAL, cp_model.FEASIBLE):
        record["departure_lower_bound"] = solver.best_objective_bound
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, record
    group_clocks = [solver.value(start) for start in model.starts]
    clocks = checked_clocks(graph, model, group_clocks)
    early, late = model.departures(group_clocks)
    record.update(early_departures=early, late_departures=late, ticks=max(clocks) + 1)
    return clocks, record


def projected_graph(physical: PhysicalGraph, *, allow_shifts: bool = False) -> Graph:
    demand, capacities = issue_resources(((op.engine, op.slot) for op in physical.ops), CAP, allow_shifts)
    predecessors: list[list[tuple[int, int]]] = [[] for _ in physical.ops]
    for (source, consumer), lag in physical.edges.items():
        predecessors[consumer].append((source, lag))
    return Graph([op.cycle for op in physical.ops], demand, predecessors, capacities, project_valu_shift=allow_shifts)


def read_input(path: Path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def main() -> int:
    from scripts.research.constant_issue_repair import instruction_digest, lift_source, verify_reference
    from scripts.reschedule_kernel import _recover_shifted, emit

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--outer", type=int, nargs=2, required=True, metavar=("ADVANCE", "DELAY"))
    parser.add_argument("--inner", type=int, nargs=2, metavar=("ADVANCE", "DELAY"))
    parser.add_argument("--release-limit", type=int, help="maximum issue groups allowed outside the inner window")
    parser.add_argument("--hint", type=Path, help="optional clock hint in source operation order")
    parser.add_argument("--project-valu-shift", action="store_true")
    parser.add_argument("--first", action="store_true", help="stop after a first checked feasible calendar")
    parser.add_argument("--all-edges", action="store_true", help="also emit precedences implied by propagated domains")
    parser.add_argument("--deterministic-time", type=float, default=8.0)
    parser.add_argument("--wall-backstop", type=float, default=600.0)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--write-kernel", type=Path, help="create a new tape after verifying a feasible calendar")
    output.add_argument("--verify-saturation", type=Path, help="verify a saturation certificate without CP-SAT")
    args = parser.parse_args()

    tape = read_input(args.kernel)
    _, physical = lift_source(tape)
    graph = projected_graph(physical, allow_shifts=args.project_valu_shift)
    source_digest = instruction_digest(tape["instrs"])
    outer = (args.outer[0], args.outer[1])
    if args.verify_saturation:
        from scripts.research.saturated_issue_windows import Window, verify_saturation

        proof = read_input(args.verify_saturation)
        if (proof["source_sha256"], proof["horizon"], proof["outer"], proof["project_valu_shift"]) != (
            source_digest,
            args.horizon,
            args.outer,
            args.project_valu_shift,
        ):
            raise ValueError("saturation certificate must match the exact input tape and scope")
        report = verify_saturation(
            graph,
            args.horizon,
            outer,
            [[Window(**row) for row in phase] for phase in proof["rounds"]],
            Window(**proof["overload"]),
        )
        print(json.dumps({"source_sha256": source_digest, "horizon": args.horizon, "outer": args.outer, **report}))
        return 0

    model = build_elastic(
        graph,
        args.horizon,
        outer=outer,
        inner=(args.inner[0], args.inner[1]) if args.inner is not None else None,
        release_limit=args.release_limit,
        hint=read_input(args.hint) if args.hint else None,
        all_edges=args.all_edges,
    )
    clocks, record = solve_elastic(graph, model, args.deterministic_time, args.wall_backstop, first=args.first)
    report = {
        "source_sha256": source_digest,
        "horizon": args.horizon,
        "outer": args.outer,
        "inner": args.inner,
        "release_limit": args.release_limit,
        "deterministic_budget": args.deterministic_time,
        "project_valu_shift": args.project_valu_shift,
        **record,
    }
    if clocks is not None and args.write_kernel:
        eligible = {
            i
            for i, op in enumerate(physical.ops)
            if args.project_valu_shift and op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE
        }
        shifted = _recover_shifted(physical, clocks, eligible)
        output = tape | {"instrs": emit(physical, clocks, shifted)}
        if "physical_postpass" in output:
            output["parent_physical_postpass"] = output.pop("physical_postpass")
        verify_reference(output, tape)
        with NamedTemporaryFile(mode="w", dir=args.write_kernel.parent) as handle:
            json.dump(output, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.link(handle.name, args.write_kernel)
        report.update(output_sha256=instruction_digest(output["instrs"]), shifted_vectors=len(shifted))
    print(json.dumps(report))
    return 0 if report["status"] in ("OPTIMAL", "FEASIBLE", "INFEASIBLE") else 2


if __name__ == "__main__":
    raise SystemExit(main())
