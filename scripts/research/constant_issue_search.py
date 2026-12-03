"""Find and encode a one-tick contraction of a straight-line kernel tape."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path

import numpy as np
from ortools.sat.python import cp_model

from problem import VLEN
from scripts.kernel_lift import CAP, NON_SHIFTABLE, Condensed, Graph, condense, simulator_cycles
from scripts.research.affine_select_repack import read_json
from scripts.research.constant_issue_repair import (
    EncodingFailure,
    instruction_digest,
    lift_source,
    recover_lifted,
    verify_reference,
)

# Relax VALU placement: binary vector ops can use eight ALU slots. Total
# arithmetic lanes and the demand that cannot switch engines still count.
CAPACITY = {"lanes": CAP["alu"] + VLEN * CAP["valu"], **CAP}
WEIGHT = {"lanes": 1, "alu": 1, "valu": 8, "load": 8, "flow": 8, "store": 8}
CUT_WEIGHT = {**WEIGHT, "valu": 1}


@dataclass
class CalendarProblem:
    groups: Condensed
    source: list[int]
    demand: list[Counter[str]]
    demand_by_engine: dict[str, np.ndarray]

    @classmethod
    def from_graph(cls, graph: Graph) -> CalendarProblem:
        groups = condense(graph)
        demand = []
        for members in groups.members:
            total = Counter()
            for i in members:
                op = graph.ops[i]
                if op.engine in ("alu", "valu"):
                    total["lanes"] += VLEN if op.engine == "valu" else 1
                if op.engine != "valu" or op.slot[0] in NON_SHIFTABLE:
                    total[op.engine] += 1
            demand.append(total)
        return cls(
            groups,
            [graph.ops[members[0]].cycle for members in groups.members],
            demand,
            {engine: np.array([row[engine] for row in demand]) for engine in CAPACITY},
        )

    def overflow(self, times) -> dict[tuple[int, str], int]:
        excess = {}
        for engine, capacity in CAPACITY.items():
            count = np.bincount(times, weights=self.demand_by_engine[engine])
            for tick in np.flatnonzero(count > capacity):
                excess[int(tick), engine] = int(count[tick] - capacity)
        return excess

    def contractions(self, edge_width: int | None):
        """Rank one-tick closed cuts at each end or across the entire tape."""
        times = np.array(self.source)
        last = max(self.source)
        # Tight edges imply that moving a child earlier also moves its parent.
        # An ancestor at zero blocks moving a group, and a descendant at last
        # forces it to move. The other groups follow one of two closed cuts.
        earliest_ancestor = times.copy()
        latest_descendant = times.copy()
        for child in reversed(self.groups.order):
            for parent, lag in self.groups.preds[child]:
                if times[parent] + lag == times[child]:
                    latest_descendant[parent] = max(latest_descendant[parent], latest_descendant[child])
        for child in self.groups.order:
            for parent, lag in self.groups.preds[child]:
                if times[parent] + lag == times[child]:
                    earliest_ancestor[child] = min(earliest_ancestor[child], earliest_ancestor[parent])
        forced = latest_descendant == last
        allowed = earliest_ancestor > 0
        if np.any(forced & ~allowed):
            return []

        seeds = []
        if edge_width is None:
            regions = (("all", range(last + 1)),)
        else:
            head = range(min(last + 1, edge_width))
            tail = range(max(0, last + 1 - edge_width), last + 1)
            regions = (("head", head), ("tail", tail))
        for side, cuts in regions:
            best = None
            best_rank = None
            for cut in cuts:
                for boundary, kind in ((latest_descendant, "early"), (earliest_ancestor, "late")):
                    moved = forced | (allowed & (boundary >= cut))
                    candidate = times - moved
                    excess = self.overflow(candidate)
                    score = overflow_cost(excess)
                    if edge_width is None:
                        # Rank all cuts by issue pressure, then concentrate the
                        # same excess into fewer ticks for the local repair.
                        rank = (
                            overflow_cost(excess, CUT_WEIGHT),
                            len({tick for tick, _ in excess}),
                            sum(excess.values()),
                            kind,
                            cut,
                        )
                    else:
                        rank = (score,)
                    if best_rank is None or rank < best_rank:
                        best_rank = rank
                        best = (score, side, cut, kind, candidate.tolist())
            if best is not None and all(best[-1] != old[-1] for old in seeds):
                seeds.append(best)
        return seeds

    def bounds(self, low, high):
        for child in self.groups.order:
            for parent, lag in self.groups.preds[child]:
                low[child] = max(low[child], low[parent] + lag)
        for parent in reversed(self.groups.order):
            for child, lag in self.groups.succs[parent]:
                high[parent] = min(high[parent], high[child] - lag)


def overflow_cost(rows, weights=WEIGHT):
    return sum(weights[engine] * excess for (_, engine), excess in rows.items())


def repair_window(problem, times, overflow, begin, end, radius, mode, budget):
    low = [max(begin, tick - radius) if begin <= tick <= end else tick for tick in times]
    high = [min(end, tick + radius) if begin <= tick <= end else tick for tick in times]
    problem.bounds(low, high)
    model = cp_model.CpModel()
    cutoff = {}
    rows = defaultdict(list)
    fixed_demand = Counter()
    for group in problem.groups.order:
        start, stop = low[group], high[group]
        if stop < begin or start > end:
            continue
        for tick in range(start, stop):
            by_tick = cutoff[group, tick] = model.new_bool_var("")
            if tick > start:
                model.add_implication(cutoff[group, tick - 1], by_tick)
            for parent, lag in problem.groups.preds[group]:
                parent_cutoff = cutoff.get((parent, tick - lag))
                if parent_cutoff is not None:
                    model.add_implication(by_tick, parent_cutoff)
            model.add_hint(by_tick, int(times[group] <= tick))
        # Demand at t uses by(t) - by(t-1), with a constant one at stop.
        for engine, count in problem.demand[group].items():
            fixed_demand[stop, engine] += count
            for tick in range(start, stop):
                rows[tick, engine].append((cutoff[group, tick], count))
                rows[tick + 1, engine].append((cutoff[group, tick], -count))

    objective = []
    incumbent_cost = 0
    for tick, engine in sorted(fixed_demand.keys() | rows.keys()):
        count = fixed_demand[tick, engine]
        terms = rows[tick, engine]
        capacity = CAPACITY[engine]
        upper = count + sum(weight for _, weight in terms if weight > 0) - capacity
        if upper <= 0:
            continue
        slack = model.new_int_var(0, upper, "")
        # Penalize violations on the side they should leave. This can walk
        # the overflow through many overlapping windows before it disappears.
        distance = {"flat": 0, "right": end - tick, "left": tick - begin}[mode]
        weight = WEIGHT[engine] * (1 + min(7, distance // 4))
        excess = overflow.get((tick, engine), 0)
        incumbent_cost += weight * excess
        model.add_hint(slack, excess)
        objective.append(weight * slack)
        model.add(
            count + cp_model.LinearExpr.weighted_sum([v for v, _ in terms], [c for _, c in terms]) <= capacity + slack
        )
    if not incumbent_cost:
        return times, 0.0

    model.add(sum(objective) <= incumbent_cost - 1)
    model.minimize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    work = solver.response_proto.deterministic_time
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return times, work
    return [
        next((tick for tick in range(start, stop) if solver.value(cutoff[group, tick])), stop)
        for group, (start, stop) in enumerate(zip(low, high, strict=True))
    ], work


WINDOWS = ((18, 2, 0.8), (28, 3, 1.2), (44, 2, 2.0), (32, 4, 3.0))


def windows_for_overflow(overflow, horizon, span, reverse):
    for tick in sorted({t for t, _ in overflow}, reverse=reverse):
        for offset in (span // 3, span // 2, 2 * span // 3, 0):
            begin = max(0, min(horizon - span, tick - offset))
            yield begin, begin + span - 1


def discover(tape, deterministic_time=75.0, edge_width=65):
    """Return a verified shorter tape (or None) and report actual CP-SAT work."""
    if not math.isfinite(deterministic_time) or deterministic_time < 0:
        raise ValueError("deterministic budget must be finite and nonnegative")
    if edge_width < 1:
        raise ValueError("edge width must be positive")
    source, graph = lift_source(tape)
    problem = CalendarProblem.from_graph(graph)
    horizon = max(problem.source)
    executed = simulator_cycles(tape["instrs"])
    report = {
        "source_cycles": executed,
        "target_ticks": horizon,
        "deterministic_budget": deterministic_time,
        "calendar_deterministic_time": 0.0,
        "encoding_deterministic_time": 0.0,
        "window_solves": 0,
        "encoding_attempts": 0,
    }

    def consumed():
        return report["calendar_deterministic_time"] + report["encoding_deterministic_time"]

    def remaining():
        return deterministic_time - consumed()

    def finish(status, result=None):
        report["status"] = status
        report["deterministic_time"] = consumed()
        return result, report

    tried = set()

    def encode(times, overflow, seed):
        # Shiftable vector issues conserve total arithmetic lanes. Literal
        # rewrites can move only LOAD and FLOW demand into other engines.
        if any(engine not in {"load", "flow"} for _, engine in overflow):
            return None
        key = tuple(times)
        if key in tried:
            return None
        tried.add(key)
        report["encoding_attempts"] += 1
        physical_times = [times[group] for group in problem.groups.group]
        try:
            result, encoding = recover_lifted(tape, physical_times, source, graph, 1.0, max(0.0, remaining()))
        except EncodingFailure as failure:
            report["encoding_deterministic_time"] += failure.deterministic_time
            return None
        report["encoding_deterministic_time"] += encoding.pop("deterministic_time")
        if encoding["cycles"] >= executed:
            return None
        report.update(encoding)
        report["seed"] = seed
        report["calendar_overflow"] = [
            {"tick": tick, "engine": engine, "excess": excess} for (tick, engine), excess in sorted(overflow.items())
        ]
        return result

    status, result = search_windows(problem, problem.contractions(edge_width), report, remaining, encode)
    return finish(status, result)


def search_windows(problem, seeds, report, remaining, accept):
    """Walk overfull rows through overlapping bounded CP-SAT windows."""
    horizon = max(problem.source)
    if not seeds:
        return "tight_path", None
    for score, side, cut, kind, seed_times in seeds:
        seed = {"side": side, "cut": cut, "closure": kind, "weighted_overflow": score}
        overflow = problem.overflow(seed_times)
        if result := accept(seed_times, overflow, seed):
            return "recovered", result

    for best_cost, side, cut, kind, best in seeds:
        seed = {"side": side, "cut": cut, "closure": kind, "weighted_overflow": best_cost}
        for span, radius, slice_time in WINDOWS:
            for mode in ("flat", "right", "flat", "left"):
                times = best
                seen = set()
                for _ in range(80):
                    if remaining() <= 0:
                        return "budget_exhausted", None
                    overflow = problem.overflow(times)
                    choices = windows_for_overflow(overflow, horizon, min(span, horizon), mode == "left")
                    window = next((key for key in choices if key not in seen), None)
                    if window is None:
                        break
                    seen.add(window)
                    repaired, work = repair_window(
                        problem, times, overflow, *window, radius, mode, min(slice_time, remaining())
                    )
                    report["window_solves"] += 1
                    report["calendar_deterministic_time"] += work
                    if repaired == times:
                        continue
                    times = repaired
                    overflow = problem.overflow(times)
                    score = overflow_cost(overflow)
                    if score < best_cost:
                        best_cost, best = score, times
                    if result := accept(times, overflow, seed):
                        return "recovered", result
    return "neighborhoods_exhausted", None


def find_flow_calendar(graph, deterministic_time):
    """Find a one-tick contraction with at most one projected FLOW excess."""
    if not math.isfinite(deterministic_time) or deterministic_time < 0:
        raise ValueError("deterministic budget must be finite and nonnegative")
    problem = CalendarProblem.from_graph(graph)
    horizon = max(problem.source)
    report = {
        "target_ticks": horizon,
        "deterministic_budget": deterministic_time,
        "calendar_deterministic_time": 0.0,
        "window_solves": 0,
    }

    def remaining():
        return deterministic_time - report["calendar_deterministic_time"]

    def accept(times, overflow, seed):
        if any(engine != "flow" for _, engine in overflow) or sum(overflow.values()) > 1:
            return None
        physical = [times[group] for group in problem.groups.group]
        if any(not 0 <= tick < horizon for tick in physical) or any(
            physical[a] + lag > physical[b] for (a, b), lag in graph.edges.items()
        ):
            raise ValueError("contraction violates the original physical dependencies or horizon")
        report["seed"] = seed
        report["calendar_overflow"] = [
            {"tick": tick, "engine": engine, "excess": excess} for (tick, engine), excess in sorted(overflow.items())
        ]
        return physical

    status, times = search_windows(problem, problem.contractions(None), report, remaining, accept)
    report["status"] = "flow_calendar" if times is not None else status
    return times, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--reference", type=Path, help="also prove memory equality against an earlier source tape")
    parser.add_argument("--deterministic-time", type=float, default=75.0, help="combined calendar and encoding budget")
    parser.add_argument("--edge-width", type=int, default=65, help="number of seed cuts scanned at each end")
    parser.add_argument("--flow-calendar", action="store_true", help="write a clock seed with up to one FLOW excess")
    args = parser.parse_args()
    if args.out.exists():
        parser.error(f"output already exists: {args.out}")
    tape = read_json(args.source)
    digest = instruction_digest(tape["instrs"])
    if args.flow_calendar:
        if args.reference:
            parser.error("--reference requires an emitted physical tape")
        _, graph = lift_source(tape)
        times, report = find_flow_calendar(graph, args.deterministic_time)
        result = None if times is None else {"source_sha256": digest, "times": times}
    else:
        result, report = discover(tape, args.deterministic_time, args.edge_width)
    report["source_sha256"] = digest
    if result is not None:
        if args.reference:
            verify_reference(result, read_json(args.reference))
        with args.out.open("x") as stream:
            stream.write(json.dumps(result, separators=(",", ":")) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if result is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
