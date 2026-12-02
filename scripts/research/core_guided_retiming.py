"""Run bounded, assumption-core-guided retiming on a whole straight-line tape."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
import json
import math
from pathlib import Path
import random
from typing import Literal

from ortools.sat.python import cp_model

import problem
from scripts.kernel_lift import CAP, Graph, check_schedule, condense, lift
from scripts.research.scratch_order_cut import decode, tape_key
from scripts.reschedule_kernel import emit
from upstream.tests import frozen_problem
from verification.memory_alias import MemLayout

Side = Literal["earlier", "later"]


class ExtendedHeader(MemLayout):
    @property
    def forest_p(self) -> int:
        return 8

    def header(self) -> list[int]:
        return super().header() + [self.size]


def lift_tape(code: list[dict], layouts: list[MemLayout]) -> Graph:
    """Validate real slot encodings and union alias edges for the selected layouts."""
    ops = decode(code, split_binary=False)
    if not ops or not layouts:
        raise ValueError("expected a nonempty instruction tape and at least one layout")
    for op in ops:
        if any(not 0 <= word < problem.SCRATCH_SIZE for word in (*op.reads, *op.writes)):
            raise ValueError("scratch operand out of bounds")
    graph = lift(code, layouts[0])
    for layout in layouts[1:]:
        other = lift(code, layout)
        for edge, lag in other.memory.items():
            graph.memory[edge] = max(graph.memory.get(edge, 0), lag)
            graph.edges[edge] = max(graph.edges.get(edge, 0), lag)
        graph.raw.update(other.raw)
    original = [op.cycle for op in graph.ops]
    if errors := check_schedule(graph, original):
        raise ValueError(f"source tape violates lifted constraints: {errors[0]}")
    return Graph(graph.ops, graph.edges, len(graph.memory), graph.raw, graph.memory, layouts[0])


@dataclass(frozen=True, order=True)
class Limit:
    group: int
    side: Side


class WindowModel:
    def __init__(
        self,
        graph: Graph,
        horizon: int,
        caps: tuple[int, int],
        hard_shifts: dict[Limit, int] | None = None,
        cut_only: tuple[int, int] | None = None,
    ):
        c = self.groups = condense(graph)
        self.source = [graph.ops[members[0]].cycle for members in c.members]
        self.demand = [Counter(graph.ops[i].engine for i in members) for members in c.members]
        self.lo = [max(0, tick - caps[0]) for tick in self.source]
        self.hi = [min(horizon - 1, tick + caps[1]) for tick in self.source]
        if hard_shifts is not None:
            self.lo, self.hi = self.active_domains(hard_shifts)
        # Propagate only hard constraints before building domains. Bounds under an
        # assumption must be reversible when that assumption is released.
        self.propagate(self.lo, self.hi)

        self.empty_domains = [i for i, (lo, hi) in enumerate(zip(self.lo, self.hi, strict=True)) if lo > hi]
        self.model = model = cp_model.CpModel()
        self.cutoffs = []
        self.impossible = {}
        if self.empty_domains:
            model.add_bool_or([])
            return

        rows = defaultdict(list)
        fixed = Counter()
        for group, (lo, hi) in enumerate(zip(self.lo, self.hi, strict=True)):
            # cutoff[t] means the group starts at or before tick t.
            cutoff = [model.new_bool_var(f"by_{group}_{tick}") for tick in range(lo, hi)]
            self.cutoffs.append(cutoff)
            if lo == hi:
                if cut_only is None:
                    for engine, count in self.demand[group].items():
                        fixed[engine, lo] += count
                continue
            at = [cutoff[0]]
            for tick, (previous, current) in enumerate(zip(cutoff, cutoff[1:]), start=lo + 1):
                model.add_implication(previous, current)
                if cut_only is not None:
                    continue
                bit = model.new_bool_var(f"at_{group}_{tick}")
                model.add_implication(bit, current)
                model.add_implication(bit, ~previous)
                model.add_bool_or([~current, previous, bit])
                at.append(bit)
            if cut_only is not None:
                continue
            at.append(~cutoff[-1])
            for tick, bit in enumerate(at, start=lo):
                for engine, count in self.demand[group].items():
                    rows[engine, tick].append((bit, count))
        for (engine, tick), choice in rows.items():
            remaining = CAP[engine] - fixed[engine, tick]
            bits, counts = zip(*choice, strict=True)
            if sum(counts) > remaining:
                model.add(cp_model.LinearExpr.weighted_sum(bits, counts) <= remaining)
        if any(n > CAP[engine] for (engine, _), n in fixed.items()):
            model.add_bool_or([])
        if cut_only is not None:
            begin, end = cut_only
            for engine, cap in CAP.items():
                model.add(
                    sum(
                        need[engine] * (self.by(group, end - 1) - self.by(group, begin - 1))
                        for group, need in enumerate(self.demand)
                        if engine in need
                    )
                    <= cap * (end - begin)
                )
        for group, preds in enumerate(c.preds):
            for pred, lag in preds:
                # Hard domain propagation handles thresholds outside either
                # group's domain; the remaining implications enforce the lag.
                for tick in range(self.lo[group], min(self.hi[group], self.hi[pred] + lag)):
                    model.add_implication(
                        self.cutoffs[group][tick - self.lo[group]], self.cutoffs[pred][tick - lag - self.lo[pred]]
                    )

    def by(self, group: int, tick: int):
        if tick < self.lo[group]:
            return 0
        if tick >= self.hi[group]:
            return 1
        return self.cutoffs[group][tick - self.lo[group]]

    def read_schedule(self, solver: cp_model.CpSolver) -> list[int]:
        times = [
            lo + sum(not solver.boolean_value(bit) for bit in cutoff)
            for lo, cutoff in zip(self.lo, self.cutoffs, strict=True)
        ]
        return [times[group] for group in self.groups.group]

    def bound(self, limit: Limit, shift: int) -> int:
        source = self.source[limit.group]
        return source - shift if limit.side == "earlier" else source + shift

    def hard_bound(self, limit: Limit) -> int:
        return (self.lo if limit.side == "earlier" else self.hi)[limit.group]

    def describe(self, limit: Limit, shift: int) -> dict:
        group = limit.group
        return {
            "group": group,
            "members": self.groups.members[group],
            "source_tick": self.source[group],
            "demand": dict(self.demand[group]),
            "side": limit.side,
            "bound": self.bound(limit, shift),
            "hard_bound": self.hard_bound(limit),
        }

    def assumptions(self, shifts: dict[Limit, int]) -> dict[int, Limit]:
        self.model.clear_assumptions()
        active = {}
        if self.empty_domains:
            return active
        for limit, shift in shifts.items():
            group, side = limit.group, limit.side
            bound, hard = self.bound(limit, shift), self.hard_bound(limit)
            redundant = hard >= bound if side == "earlier" else hard <= bound
            if redundant:
                continue
            lo, hi = self.lo[group], self.hi[group]
            # A bound outside the other end of its hard domain is a single
            # false assumption (e.g. the final operation may have to advance).
            if bound < lo or bound > hi:
                if limit not in self.impossible:
                    self.impossible[limit] = self.model.new_int_var(0, 0, f"fixed_false_{side}_{group}")
                lit = self.impossible[limit]
            elif side == "earlier":
                lit = ~self.cutoffs[group][bound - lo - 1]
            else:
                lit = self.cutoffs[group][bound - lo]
            active[lit.index] = limit
            self.model.add_assumption(lit)
        return active

    def propagate(self, lo: list[int], hi: list[int]) -> None:
        c = self.groups
        for group in c.order:
            for pred, lag in c.preds[group]:
                lo[group] = max(lo[group], lo[pred] + lag)
        for group in reversed(c.order):
            for succ, lag in c.succs[group]:
                hi[group] = min(hi[group], hi[succ] - lag)

    def active_domains(self, shifts: dict[Limit, int]) -> tuple[list[int], list[int]]:
        lo = [max(self.lo[i], tick - shifts[Limit(i, "earlier")]) for i, tick in enumerate(self.source)]
        hi = [min(self.hi[i], tick + shifts[Limit(i, "later")]) for i, tick in enumerate(self.source)]
        return lo, hi

    def capacity_cut(self, shifts: dict[Limit, int], begin: int, end: int) -> dict:
        lo, hi = self.active_domains(shifts)
        self.propagate(lo, hi)
        empty = sum(l > u for l, u in zip(lo, hi, strict=True))
        demand = Counter()
        for l, u, need in zip(lo, hi, self.demand, strict=True):
            if begin <= l <= u < end:
                demand.update(need)
        return {
            "interval": [begin, end],
            "empty_domains": empty,
            "demand": {engine: demand[engine] for engine in CAP},
            "capacity": {engine: cap * (end - begin) for engine, cap in CAP.items()},
        }


def tick_choices(lo: list[int], hi: list[int]) -> int:
    return sum(max(0, u - l + 1) for l, u in zip(lo, hi, strict=True))


def solve(search: WindowModel, seconds: float, workers: int) -> tuple[cp_model.CpSolver, cp_model.CpSolverStatus]:
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = workers
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.linearization_level = 0
    status = solver.solve(search.model)
    if status == cp_model.MODEL_INVALID:
        raise RuntimeError(f"invalid retiming model: {solver.solution_info()}")
    return solver, status


def verify_core(model: WindowModel, core: dict[Limit, int], seconds: float) -> dict:
    def status_for(shifts):
        model.assumptions(shifts)
        solver, status = solve(model, seconds, 1)
        return solver.status_name(status)

    status = status_for(core)
    deletions = []
    for limit in core:
        trial = {key: shift for key, shift in core.items() if key != limit}
        deletions.append({"group": limit.group, "side": limit.side, "status": status_for(trial)})
    return {
        "core_only": status,
        "deletions": deletions,
        "inclusion_minimal": status == "INFEASIBLE" and all(d["status"] in ("OPTIMAL", "FEASIBLE") for d in deletions),
    }


def retime(
    graph: Graph,
    horizon: int,
    initial: tuple[int, int],
    caps: tuple[int, int],
    *,
    step: int = 1,
    rounds: int = 8,
    seconds: float = 30,
    retry_workers: int = 0,
    capacity_cut: tuple[int, int] | None = None,
    focus_cut: bool = False,
    check_cut_core: bool = False,
    report: Callable[[dict], None] = lambda _: None,
) -> tuple[list[int] | None, list[dict]]:
    if (
        horizon < 1
        or any(not 0 <= start <= cap for start, cap in zip(initial, caps, strict=True))
        or min(step, rounds, seconds) <= 0
        or not math.isfinite(seconds)
        or retry_workers < 0
    ):
        raise ValueError("expected positive horizon, step, rounds and time, and 0 <= initial shifts <= caps")
    if capacity_cut is not None and not 0 <= capacity_cut[0] < capacity_cut[1] <= horizon:
        raise ValueError("capacity cut must lie inside the target horizon")
    if focus_cut and capacity_cut is None:
        raise ValueError("focus requires a capacity cut interval")
    if check_cut_core and not focus_cut:
        raise ValueError("cut core checking requires a focused cut")
    search = WindowModel(graph, horizon, caps)
    focus = WindowModel(graph, horizon, caps, cut_only=capacity_cut) if focus_cut else None
    shifts = {
        Limit(group, side): initial[i]
        for group in range(len(search.source))
        for i, side in enumerate(("earlier", "later"))
    }
    records = []

    def run(model: WindowModel, index: int, mode: str, assumptions: dict[int, Limit], workers: int):
        solver, status = solve(model, seconds, workers)
        proto = model.model.proto
        record = {
            "round": index + 1,
            "mode": mode,
            "status": solver.status_name(status),
            "wall_seconds": round(solver.wall_time, 3),
            "assumptions": len(assumptions),
            "workers": workers,
            "variables": len(proto.variables),
            "constraints": len(proto.constraints),
            "hard_tick_choices": tick_choices(model.lo, model.hi),
            "active_tick_choices": tick_choices(*model.active_domains(shifts)),
            "earlier_shifts": dict(Counter(shifts[limit] for limit in shifts if limit.side == "earlier")),
            "later_shifts": dict(Counter(shifts[limit] for limit in shifts if limit.side == "later")),
        }
        if capacity_cut is not None:
            record["capacity_cut"] = model.capacity_cut(shifts, *capacity_cut)
        schedule = None
        if mode != "cut_core" and status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            schedule = model.read_schedule(solver)
            lo, hi = model.active_domains(shifts)
            if any(
                not lo[group] <= tick <= hi[group] for group, tick in zip(model.groups.group, schedule, strict=True)
            ):
                raise RuntimeError("solver schedule violates a shift limit")
            if check_schedule(graph, schedule):
                raise RuntimeError("solver schedule violates the lifted tape")
        if status == cp_model.INFEASIBLE and mode != "hard_retry":
            core = sorted({assumptions[lit] for lit in solver.sufficient_assumptions_for_infeasibility()})
            if mode == "cut_core" and check_cut_core and core:
                record["core_verification"] = verify_core(model, {limit: shifts[limit] for limit in core}, seconds)
            support = []
            for limit in core:
                info = model.describe(limit, shifts[limit])
                cap = caps[0 if limit.side == "earlier" else 1]
                shifts[limit] = min(shifts[limit] + step, cap)
                support.append(info | {"next_bound": search.bound(limit, shifts[limit])})
            record["support"] = support
        if model.empty_domains:
            record["hard_empty_domains"] = model.empty_domains
        report(record)
        records.append(record)
        return schedule

    for index in range(rounds):
        # Core extraction requires a single worker and a satisfaction model.
        if focus is not None:
            cut = focus.capacity_cut(shifts, *capacity_cut)
            if any(cut["demand"][engine] > capacity for engine, capacity in cut["capacity"].items()):
                run(focus, index, "cut_core", focus.assumptions(shifts), 1)
                if records[-1].get("support"):
                    continue
                if records[-1]["status"] == "INFEASIBLE":
                    return None, records
        schedule = run(search, index, "assumptions", search.assumptions(shifts), 1)
        if records[-1].get("support"):
            continue
        if records[-1]["status"] == "UNKNOWN" and retry_workers:
            # The same active limits can be enforced as hard domains. This can
            # shrink the model and permits parallel search, without widening.
            hard = WindowModel(graph, horizon, caps, hard_shifts=shifts)
            schedule = run(hard, index, "hard_retry", {}, retry_workers)
        return schedule, records
    return None, records


def check_frame(code: list[dict], layout: MemLayout, seeds: list[int]) -> list[dict]:
    simulator = frozen_problem if layout.forest_p == 7 else problem
    result = []
    for seed in seeds:
        random.seed(seed)
        tree = simulator.Tree.generate(layout.forest_height)
        inputs = simulator.Input.generate(tree, layout.batch_size, layout.rounds)
        memory = simulator.build_mem_image(tree, inputs)
        expected = list(simulator.reference_kernel2(memory.copy()))[-1]
        machine = simulator.Machine(memory, code, simulator.DebugInfo({}), n_cores=simulator.N_CORES)
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        indices, values = memory[5:7]
        end = values + layout.batch_size
        if (
            machine.mem[values:end] != expected[values:end]
            or machine.mem[:indices] != memory[:indices]
            or machine.mem[end:] != memory[end:]
        ):
            raise ValueError(f"header {layout.forest_p}, seed {seed}: output or strong frame changed")
        result.append({"header_words": layout.forest_p, "seed": seed, "cycles": machine.cycle})
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--header-words", type=int, choices=(7, 8), nargs="+", default=[7])
    parser.add_argument("--initial", type=int, nargs=2, default=(1, 0), metavar=("EARLIER", "LATER"))
    parser.add_argument("--caps", type=int, nargs=2, default=(2, 1), metavar=("EARLIER", "LATER"))
    parser.add_argument("--step", type=int, default=1)
    parser.add_argument("--rounds", type=int, default=8)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument(
        "--retry-workers",
        type=int,
        default=0,
        help="retry UNKNOWN with the same windows as hard bounds and this many workers",
    )
    parser.add_argument(
        "--capacity-cut",
        type=int,
        nargs=2,
        metavar=("BEGIN", "END"),
        help="also report compulsory issue in this half-open interval",
    )
    parser.add_argument(
        "--focus-cut",
        action="store_true",
        help="extract a core from a violated aggregate cut before full issue-capacity search",
    )
    parser.add_argument(
        "--check-cut-core", action="store_true", help="replay each focused core alone and with each bound deleted"
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="save a witness after output and frame replay")
    args = parser.parse_args()
    kernel = json.loads(args.kernel.read_bytes())
    if "relaxed_scratch" in kernel:
        raise ValueError("expected a machine-legal source tape")
    meta = MemLayout.from_metadata(kernel)
    layouts = [
        (MemLayout if n == 7 else ExtendedHeader)(meta.forest_height, meta.batch_size, meta.rounds)
        for n in sorted(set(args.header_words))
    ]
    code = kernel["instrs"]
    graph = lift_tape(code, layouts)
    summary = {
        "tape_sha256": tape_key(code),
        "source_ticks": len(code),
        "horizon": args.horizon,
        "header_words": sorted(set(args.header_words)),
        "initial_shifts": args.initial,
        "outer_caps": args.caps,
        "step": args.step,
        "solve_seconds": args.seconds,
        "retry_workers": args.retry_workers,
        "focus_cut": args.focus_cut,
        "check_cut_core": args.check_cut_core,
        "ops": graph.n,
        "precedences": len(graph.edges),
        "memory_edges": graph.mem_edges,
        "bounds": "inclusive relative to source issue ticks",
        "rounds": [],
    }

    def record(report):
        summary["rounds"].append(report)
        args.report.write_text(json.dumps(summary, indent=2) + "\n")
        brief = {k: v for k, v in report.items() if k not in ("support", "core_verification")}
        brief["core_size"] = len(report.get("support", []))
        if verification := report.get("core_verification"):
            brief["inclusion_minimal"] = verification["inclusion_minimal"]
        print(json.dumps(brief), flush=True)

    schedule, _ = retime(
        graph,
        args.horizon,
        tuple(args.initial),
        tuple(args.caps),
        step=args.step,
        rounds=args.rounds,
        seconds=args.seconds,
        retry_workers=args.retry_workers,
        capacity_cut=tuple(args.capacity_cut) if args.capacity_cut else None,
        focus_cut=args.focus_cut,
        check_cut_core=args.check_cut_core,
        report=record,
    )
    if schedule is None:
        return 1
    candidate = emit(graph, schedule)
    summary["candidate_sha256"] = tape_key(candidate)
    summary["frame_replay"] = [
        measurement for layout in layouts for measurement in check_frame(candidate, layout, [123, 9241])
    ]
    if any(sample["cycles"] > args.horizon for sample in summary["frame_replay"]):
        raise RuntimeError("simulator exceeded the requested horizon")
    args.report.write_text(json.dumps(summary, indent=2) + "\n")
    if args.out:
        args.out.write_text(json.dumps(kernel | {"instrs": candidate}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
