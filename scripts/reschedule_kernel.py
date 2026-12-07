#!/usr/bin/env python3
"""Reschedule the exact ops of a kernel (e.g. a public leaderboard kernel) and validate it.

    uv run python -m scripts.reschedule_kernel kernel.json --graph NAME.graph.json \\
        --cpsat-deterministic-time 300 --save-kernel out.json

The retimer keeps the operators and physical scratch addresses. By default it moves
only issue cycles. The dependency graph comes from ``scripts/kernel_lift.py`` (exact scratch RAW/WAR/WAW
edges on lane words and Z3-exact memory edges); pass ``--graph`` to reuse one written by
``kernel_lift.py --save-graph-dir``, otherwise the kernel is lifted here.

Two schedulers, both written for an arbitrary externally supplied op graph:

* greedy: cycle-by-cycle list scheduling, highest remaining critical path first (the same
  priority family as our Rust greedy's critical-path mode), with zero-latency successors
  allowed into the same cycle;
* CP-SAT: one start variable per op in [ASAP, horizon - height], precedence with latencies,
  one cumulative per engine (ALU 12, VALU 6, load 2, store 2, flow 1), minimise makespan,
  warm-started from a hint schedule (greedy, or the kernel's own schedule with
  ``--hint original``). This is "CP-SAT on their ops", the same solver and constraint
  form as our model, not our SSA pipeline (which needs SSA values, not fixed addresses).

``--cpsat-mandatory-window-floor`` certifies additional makespan lower bounds using
two-sided issue windows of mandatory physical engine operations.

``--value-deps`` schedules on value dependencies only (addresses re-allocated): the
write-after-read/write-after-write scratch edges are dropped, so no kernel is emitted; it is a
relaxation whose CP-SAT bound holds for any re-allocation.

``--valu-shift`` lets CP-SAT run any VALU op except multiply_add/vbroadcast as 8 scalar ALU
ops in the same cycle (our VALU->ALU shift): an encoding freedom, so off by default.
``--project-valu-shift`` allows the same encodings through pooled per-cycle capacity.
It selects the concrete scalar issues after CP-SAT chooses the issue cycles.
``--revectorize-alu`` also lets matching physical ALU octets issue as one VALU.
An unselected octet retains independent scalar issue times.

CP-SAT here is the OR-Tools Python wheel. Do not import it into a process that has imported
``scheduler_rs`` (which links the Homebrew OR-Tools library): the two crash together; run
this script as its own process.

Every emitted schedule is run on the upstream simulator against the reference for
``--seeds`` random inputs. Use ``--seeds 0`` for a scheduler-only run. ``--save-kernel``
writes a kernel JSON for ``scripts/check_upstream.sh --kernel`` after a pass or an
explicit scheduler-only run.
"""

from __future__ import annotations

import argparse
import collections
import heapq
import hashlib
from itertools import zip_longest
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.kernel_lift import (  # noqa: E402
    CAP,
    ENGINES,
    NON_SHIFTABLE,
    VLEN,
    asap,
    check_schedule,
    condense,
    heights,
    lift,
    load_graph,
    value_dependency_graph,
)
from scripts.kernel_memory_use import peak_live_words, scratch_values  # noqa: E402
from scripts.research.retiming_windows import mandatory_window_floor, price_issue_domains  # noqa: E402
from scripts.research.retiming_revectorization import alu_octets, verified_octets  # noqa: E402
from scripts.research.window_escape import window_escape_domains  # noqa: E402
from verification.memory_alias import MemLayout, load_kernel, trace_memory  # noqa: E402


# =============================================================================
# Greedy list scheduler
# =============================================================================


def greedy(g, priority: str = "height", *, project_valu_shift: bool = False) -> list[int]:
    """List-schedule the graph, one co-issue group (usually a single op) at a time.
    `priority`: "height" (longest path to the end first, ties by earliest original cycle),
    "height-late" (ties by latest original cycle), or "original" (original cycle first).
    Set `project_valu_shift` to allow synchronous scalar encodings in the calendar.
    """
    c = condense(g)
    h = heights(g, c)
    m = len(c.members)
    capacities = CAP
    if project_valu_shift:
        from scripts.research.retiming_price_certificate import issue_resources

        projected, capacities = issue_resources(((op.engine, op.slot) for op in g.ops), CAP, True)
        need = []
        for members in c.members:
            demand = collections.Counter()
            for i in members:
                demand.update(projected[i])
            need.append(demand)
    else:
        need = [collections.Counter(g.ops[i].engine for i in members) for members in c.members]
    remaining = [len(p) for p in c.preds]
    earliest = [0] * m
    start = [-1] * g.n

    def key(x: int):
        first = c.members[x][0]
        if priority == "original":
            return (g.ops[first].cycle, first)
        cycle = g.ops[first].cycle
        return (-h[first], -cycle if priority == "height-late" else cycle, first)

    waiting: dict[int, list[int]] = collections.defaultdict(list)  # cycle -> groups ready then
    waiting[0] = [x for x in range(m) if remaining[x] == 0]
    heap: list = []
    placed = 0
    t = 0
    while placed < m:
        for x in waiting.pop(t, []):
            heapq.heappush(heap, (key(x), x))
        used = collections.Counter()
        deferred = []
        while heap:
            _, x = heapq.heappop(heap)
            if any(used[e] + k > capacities[e] for e, k in need[x].items()):
                deferred.append(x)
                continue
            used.update(need[x])
            for i in c.members[x]:
                start[i] = t
            placed += 1
            for y, lat in c.succs[x]:
                earliest[y] = max(earliest[y], t + lat)
                remaining[y] -= 1
                if remaining[y] == 0:
                    if earliest[y] <= t:
                        heapq.heappush(heap, (key(y), y))
                    else:
                        waiting[earliest[y]].append(y)
        waiting[t + 1].extend(deferred)
        t += 1
        if t > 10 * g.n + 10:
            raise RuntimeError("greedy made no progress")
    return start


# =============================================================================
# CP-SAT
# =============================================================================


def capacity_window_floor(
    g,
    heads: list[int],
    heights: list[int],
    shiftable: set[int],
    *,
    flexible_alu: set[int] | frozenset[int] = frozenset(),
) -> dict | None:
    """Strongest head-only or tail-only engine capacity bound and its witness.

    An issue with head >= t uses a cycle in [t, M), and an issue with
    height >= q + 1 uses a cycle in [0, M - q). All members of a zero-lag
    component have the same head and height, and every member consumes slots.
    """
    caps = dict(CAP)
    if shiftable or flexible_alu:
        caps["arithmetic lanes"] = VLEN * CAP["valu"] + CAP["alu"]
        caps["vector issues"] = CAP["valu"] + CAP["alu"] // VLEN
    head_work = {engine: collections.Counter() for engine in caps}
    tail_work = {engine: collections.Counter() for engine in caps}
    for i, op in enumerate(g.ops):
        work = [] if i in shiftable or i in flexible_alu else [(op.engine, 1)]
        if shiftable or flexible_alu:
            if op.engine == "valu":
                work.extend((("arithmetic lanes", VLEN), ("vector issues", 1)))
            elif op.engine == "alu":
                work.append(("arithmetic lanes", 1))
        for engine, slots in work:
            head_work[engine][heads[i]] += slots
            tail_work[engine][heights[i] - 1] += slots

    best = None
    for side, by_engine in (("head", head_work), ("tail", tail_work)):
        for engine, levels in by_engine.items():
            cap = caps[engine]
            work = 0
            # The charged set changes only at an observed level. Within a gap
            # the highest threshold for the same set gives the strongest bound.
            for level in sorted(levels, reverse=True):
                work += levels[level]
                bound = level + (work + cap - 1) // cap
                if best is None or bound > best["bound"]:
                    best = dict(bound=bound, side=side, threshold=level, engine=engine, work=work, capacity=cap)
    return best


def _recover_shifted(g, schedule, eligible, revectorized=()):
    """Shift the first eligible issues at each tick until all VALUs fit."""
    vectors = collections.Counter(schedule[lanes[0]] for lanes in revectorized)
    candidates = collections.defaultdict(list)
    for i, (op, tick) in enumerate(zip(g.ops, schedule, strict=True)):
        if op.engine == "valu":
            vectors[tick] += 1
            if i in eligible:
                candidates[tick].append(i)
    shifted = set()
    for tick, count in vectors.items():
        excess = max(0, count - CAP["valu"])
        if excess > len(candidates[tick]):
            raise ValueError(f"no legal vector encoding at tick {tick}")
        shifted.update(candidates[tick][:excess])
    return shifted


def certified_price_floor(g, heads, heights, lower, certificate, *, shiftable, flexible_alu, cutoff_budget=0):
    """Verify the price on the model's own edges and issue demands."""
    from scripts.research.retiming_price_certificate import Graph, integer, issue_resources, verify

    target = integer(certificate.horizon, "horizon", 1)
    earlier = integer(certificate.earlier, "earlier shift")
    later = integer(certificate.later, "later shift")
    result = {"target": target}
    if target < lower:
        return result | {"status": "dominated"}
    if (shiftable or flexible_alu) and not certificate.project_valu_shift:
        return result | {"status": "incompatible encoding"}
    cycles = [op.cycle for op in g.ops]
    # Below the target, every schedule has heads[i] <= start[i] <= target - heights[i].
    # A proof that excludes only part of that interval cannot tighten global makespan.
    if any(
        max(0, tick - earlier) > head or tick + later < target - tail
        for tick, head, tail in zip(cycles, heads, heights, strict=True)
    ):
        return result | {"status": "incompatible radius"}
    demand, capacities = issue_resources(((op.engine, op.slot) for op in g.ops), CAP, certificate.project_valu_shift)
    # Scalar members of an optional octet still count toward arithmetic
    # lane work at their issue ticks. They need no ALU slot if fused.
    for i in flexible_alu:
        demand[i].pop("alu")
    graph = Graph(cycles, demand, g.preds(), capacities, project_valu_shift=certificate.project_valu_shift)
    if cutoff_budget:
        from scripts.research.retiming_price_propagation import propagate

        conditional = propagate(graph, certificate, cutoff_budget)
        checked = conditional.result
        graph_key = (
            [(op.cycle, op.engine, op.slot) for op in g.ops],
            sorted(g.edges.items()),
            sorted(shiftable),
            sorted(flexible_alu),
        )
        result.update(
            cutoff_tests=conditional.cutoff_tests,
            proved_cutoffs=[asdict(cut) for cut in conditional.proved_cutoffs],
            graph_sha256=hashlib.sha256(json.dumps(graph_key, separators=(",", ":")).encode()).hexdigest(),
            certificate_sha256=hashlib.sha256(
                json.dumps(asdict(certificate), separators=(",", ":"), sort_keys=True).encode()
            ).hexdigest(),
        )
    else:
        checked = verify(graph, certificate)
    result.update(asdict(checked))
    if checked.status in ("capacity_infeasible", "precedence_infeasible"):
        result["bound"] = target + 1
    return result


class RetimingBackendError(IndexError):
    """The known retiming presolve exception also occurred without a hint."""

    def __init__(self, attempts):
        super().__init__(attempts[-1]["error"])
        self.attempts = attempts


def solve_retiming_model(model, solver, retry_without_hint, *, callback=None):
    """Retry this exact model after the 9.15 hinted presolve failure."""
    from ortools.sat.python import cp_model

    def failed(error, hinted):
        return {
            "status": "ERROR",
            "stop": "backend error",
            "error": str(error),
            "hinted": hinted,
            "deterministic_time": None,
        }

    def solve(backend):
        return backend.Solve(model) if callback is None else backend.Solve(model, callback)

    try:
        return solver, solve(solver), []
    except IndexError as error:
        if not retry_without_hint or not model.proto.solution_hint.vars or str(error) != "absl::btree_map::at":
            raise
        attempts = [failed(error, True)]

    model.clear_hints()
    cold = cp_model.CpSolver()
    cold.parameters.copy_from(solver.parameters)
    try:
        return cold, solve(cold), attempts
    except IndexError as error:
        if str(error) != "absl::btree_map::at":
            raise
        raise RetimingBackendError([*attempts, failed(error, False)]) from error


def cpsat(
    g,
    hint: list[int],
    deterministic_time: float,
    time_limit: float,
    workers: int = 8,
    valu_shift: bool = False,
    log: bool = True,
    seed: int = 0,
    *,
    use_capacity_floor: bool = True,
    use_mandatory_window_floor: bool = False,
    propagate_mandatory_windows: bool = False,
    use_window_escape: bool = False,
    project_valu_shift: bool = False,
    revectorize_alu: bool = False,
    source_octets: tuple[tuple[int, ...], ...] | None = None,
    optional_octets: tuple[tuple[int, ...], ...] | None = None,
    target_horizon: int | None = None,
    price_certificates=(),
    price_cutoff_budget: int = 0,
    use_hint: bool = True,
    retry_without_hint: bool = False,
    record_first_incumbent: bool = False,
):
    """Minimise makespan over the graph; returns (start, shifted op set, info dict)."""
    from ortools.sat.python import cp_model

    from scripts.research.solver_budget import budget_stop

    c = condense(g)
    lo = asap(g, c)
    h = heights(g, c)
    shiftable = {
        i
        for i, op in enumerate(g.ops)
        if (valu_shift or revectorize_alu) and op.engine == "valu" and op.slot[0] not in NON_SHIFTABLE
    }
    if source_octets is not None and revectorize_alu:
        raise ValueError("source octets and discovered ALU octets are alternative modes")
    if optional_octets is not None:
        if revectorize_alu or source_octets is not None:
            raise ValueError("specify only one source of fusion choices")
        allowed = set(alu_octets(g.ops))
        if len(set(optional_octets)) != len(optional_octets) or any(group not in allowed for group in optional_octets):
            raise ValueError("invalid optional fusion choices")
        octets = optional_octets
    else:
        octets = alu_octets(g.ops) if revectorize_alu else (source_octets or ())
    warm_fusions = set(source_octets or ())
    if warm_fusions:
        verified_octets(g.ops, hint, octets)
    flexible_alu = {lane for lanes in octets for lane in lanes}
    critical_path = max(lo[i] + h[i] for i in range(g.n))
    floor = capacity_window_floor(g, lo, h, shiftable, flexible_alu=flexible_alu) if use_capacity_floor else None
    lower = max(critical_path, floor["bound"]) if floor else critical_path
    horizon = target_horizon if target_horizon is not None else max(s + 1 for s in hint)
    use_mandatory_window_floor |= propagate_mandatory_windows
    window = (
        mandatory_window_floor(
            g,
            c,
            lo,
            h,
            shiftable,
            flexible_alu,
            lower=lower,
            horizon=horizon,
            propagate=propagate_mandatory_windows,
        )
        if use_mandatory_window_floor
        else None
    )
    window_info = {"mandatory_window_floor": window} if use_mandatory_window_floor else {}
    if window is not None:
        lower = window["bound"]
    price_bound = 0
    price_info = {}
    cutoffs = []
    if price_certificates and horizon >= critical_path:
        candidates = sorted(price_certificates, key=lambda candidate: candidate.horizon, reverse=True)
        checks = []
        remaining = price_cutoff_budget
        for certificate in candidates:
            budget = remaining if certificate.horizon >= horizon else 0
            price = certified_price_floor(
                g, lo, h, lower, certificate, shiftable=shiftable, flexible_alu=flexible_alu, cutoff_budget=budget
            )
            checks.append(price)
            price_bound = price.get("bound", 0)
            remaining -= price.get("cutoff_tests", 0)
            cutoffs.extend(price.get("proved_cutoffs", ()))
            if price_bound or price["status"] == "dominated":
                break
        price_info["price_floor"] = checks[-1]
        if len(candidates) > 1:
            price_info["price_checks"] = checks
        lower = max(lower, price_bound)
    upper = [horizon - height for height in h]
    contradictory_domains = False
    if cutoffs and price_bound <= horizon:
        previous_lo, previous_hi = lo, upper
        lo, upper = price_issue_domains(c, lo, upper, cutoffs)
        contradictory_domains = any(a > b for a, b in zip(lo, upper, strict=True))
        price_info["price_tightened_ops"] = sum(
            a > want_a or b < want_b for a, want_a, b, want_b in zip(lo, previous_lo, upper, previous_hi, strict=True)
        )
        price_info["price_newly_fixed_ops"] = sum(
            a == b and want_a != want_b
            for a, want_a, b, want_b in zip(lo, previous_lo, upper, previous_hi, strict=True)
        )
        lower = max(lower, max(a + height for a, height in zip(lo, h, strict=True)))
    escape_info = {}
    guarded_deadlines = []
    escape_infeasible = False
    if use_window_escape and lower <= horizon:
        lower, upper, guarded_deadlines, probes = window_escape_domains(
            g, c, lo, upper, h, lower, horizon, excluded=shiftable | flexible_alu
        )
        escape_info = {"window_escape": {"probes": probes, "guarded_deadlines": len(guarded_deadlines)}}
        escape_infeasible = lower > horizon
    window_infeasible = window is not None and window["bound"] > horizon
    if (
        horizon < critical_path
        or price_bound > horizon
        or contradictory_domains
        or window_infeasible
        or escape_infeasible
    ):
        if contradictory_domains:
            price_bound = max(price_bound, horizon + 1)
        proof_source = "critical_path" if horizon < critical_path else "resource_price"
        if contradictory_domains:
            proof_source = "resource_price_domains"
        if window_infeasible:
            proof_source = "mandatory_window"
        if escape_infeasible:
            proof_source = "window_escape"
        return (
            None,
            set(),
            {
                "status": "INFEASIBLE",
                "bound": lower
                if escape_infeasible
                else max(critical_path, price_bound, window["bound"] if window is not None else 0),
                "critical_path": critical_path,
                "capacity_floor": floor,
                "horizon": horizon,
                "deterministic_time": 0.0,
                "stop": "proof",
                "proof_source": proof_source,
                **window_info,
                **price_info,
                **escape_info,
            },
        )
    m = cp_model.CpModel()
    start = [m.NewIntVar(lo[i], upper[i], f"s{i}") for i in range(g.n)]
    for (s, d), lat in sorted(g.edges.items()):
        m.Add(start[d] >= start[s] + lat)
    makespan = m.NewIntVar(min(lower, horizon), horizon, "makespan")
    if guarded_deadlines:
        first_horizon = m.NewBoolVar("window_escape_first_horizon")
        m.Add(makespan == lower).OnlyEnforceIf(first_horizon)
        m.Add(makespan >= lower + 1).OnlyEnforceIf(first_horizon.Not())
        for i, deadline in guarded_deadlines:
            m.Add(start[i] <= deadline).OnlyEnforceIf(first_horizon)
    if lower > horizon:
        m.Add(makespan >= lower)
    # Every op reaches a sink in the condensed graph. Ops in a co-issue group
    # have equal starts, even when each one has successors inside that group.
    for group, successors in enumerate(c.succs):
        if not successors:
            m.Add(makespan >= start[c.members[group][0]] + 1)
    capacities = {engine: CAP[engine] for engine in ENGINES}
    project = (bool(octets) and source_octets is None) or (bool(shiftable) and (project_valu_shift or revectorize_alu))
    if project:
        capacities["arithmetic lanes"] = CAP["alu"] + VLEN * CAP["valu"]
    by_engine: dict[str, list] = collections.defaultdict(list)
    shift_vars = {}
    fusions = {}
    vector_choices = collections.defaultdict(list)
    for lanes in octets:
        fused = m.new_bool_var(f"fuse_{lanes[0]}")
        fusions[lanes] = fused
        for lane in lanes[1:]:
            m.add(start[lane] == start[lanes[0]]).only_enforce_if(fused)
        by_engine["valu"].append((m.new_optional_fixed_size_interval_var(start[lanes[0]], 1, fused, ""), 1))
        for lane in lanes:
            vector_choices[lane].append(fused)
        if use_hint:
            m.add_hint(fused, int(lanes in warm_fusions))
    scalar_guards = {}
    for lane, options in vector_choices.items():
        if len(options) == 1:
            scalar_guards[lane] = ~options[0]
        else:
            scalar = m.new_bool_var(f"scalar_{lane}")
            m.add_exactly_one([scalar, *options])
            if use_hint:
                m.add_hint(scalar, 1)
            scalar_guards[lane] = scalar
    for i, op in enumerate(g.ops):
        e = op.engine
        if i in scalar_guards and not project:
            interval = m.new_optional_fixed_size_interval_var(start[i], 1, scalar_guards[i], "")
            by_engine["alu"].append((interval, 1))
        elif project and e in ("alu", "valu"):
            # For a fixed tick, A scalar and V vector issues need at least
            # max(0, V - VALU capacity) vector issues to shift. The mandatory
            # VALU row guarantees enough eligible issues, and the lane row
            # guarantees that the ALUs can absorb exactly that many.
            interval = m.NewFixedSizeIntervalVar(start[i], 1, f"i{i}")
            by_engine["arithmetic lanes"].append((interval, VLEN if e == "valu" else 1))
            if i in scalar_guards:
                by_engine["alu"].append((m.new_optional_fixed_size_interval_var(start[i], 1, scalar_guards[i], ""), 1))
            elif i not in shiftable:
                by_engine[e].append((interval, 1))
        elif i in shiftable:
            s = m.NewBoolVar(f"shift{i}")
            shift_vars[i] = s
            by_engine["valu"].append((m.NewOptionalFixedSizeIntervalVar(start[i], 1, ~s, f"v{i}"), 1))
            by_engine["alu"].append((m.NewOptionalFixedSizeIntervalVar(start[i], 1, s, f"a{i}"), VLEN))
            if use_hint:
                m.AddHint(s, 0)
        else:
            by_engine[e].append((m.NewFixedSizeIntervalVar(start[i], 1, f"i{i}"), 1))
    for e, cap in capacities.items():
        if issues := by_engine[e]:
            m.AddCumulative([iv for iv, _ in issues], [d for _, d in issues], cap)
    if use_hint:
        for i in range(g.n):
            tick = (
                min(max(hint[i], lo[i]), upper[i])
                if target_horizon is not None or cutoffs or use_window_escape
                else hint[i]
            )
            m.AddHint(start[i], tick)
        if guarded_deadlines:
            m.AddHint(first_horizon, int(horizon == lower))
        m.AddHint(makespan, horizon)
    m.Minimize(makespan)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.max_deterministic_time = deterministic_time
    p.max_time_in_seconds = time_limit
    p.num_workers = workers
    p.random_seed = seed
    p.log_search_progress = log
    # Same search settings as our Rust model (cpsat_scheduler/model.rs build_sat_parameters):
    # interleave_search makes the result independent of thread timing, so with a
    # deterministic-time budget the same command gives the same schedule.
    p.interleave_search = True
    p.linearization_level = 2
    p.cp_model_probing_level = 2
    p.randomize_search = True
    first_incumbent = {}

    class FirstIncumbent(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            if not first_incumbent:
                first_incumbent.update(objective=int(self.objective_value), deterministic_time=self.deterministic_time)

    callback = FirstIncumbent() if record_first_incumbent else None
    solver, status, attempts = solve_retiming_model(m, solver, retry_without_hint, callback=callback)
    response = solver.ResponseProto()
    name = solver.StatusName(status)
    stop = budget_stop(name, response.deterministic_time, deterministic_time, response.wall_time, time_limit)
    info = {
        "status": name,
        "objective": solver.ObjectiveValue() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        "bound": solver.BestObjectiveBound(),
        "deterministic_time": response.deterministic_time,
        "wall_seconds": round(response.wall_time, 1),
        "hit_wall_clock": stop == "wall-clock backstop",
        "stop": stop,
        "horizon": horizon,
        "encoding": "projected" if project else ("explicit" if shiftable else "fixed"),
        "model_variables": len(m.proto.variables),
        "model_constraints": len(m.proto.constraints),
        "branches": response.num_branches,
        "critical_path": critical_path,
        "capacity_floor": floor,
        **window_info,
        **price_info,
        **escape_info,
    }
    if attempts:
        info["attempts"] = [
            *attempts,
            {"status": name, "stop": stop, "hinted": False, "deterministic_time": response.deterministic_time},
        ]
    if record_first_incumbent:
        info["first_incumbent"] = first_incumbent or None
    if source_octets is not None:
        info["encoding"] = "independent"
    if revectorize_alu or source_octets is not None or optional_octets is not None:
        info["octet_candidates"] = len(octets)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, set(), info
    sched = [solver.Value(v) for v in start]
    fused = tuple(lanes for lanes, literal in fusions.items() if solver.value(literal))
    if revectorize_alu or source_octets is not None or optional_octets is not None:
        info["revectorized"] = fused
    shifted = (
        _recover_shifted(g, sched, shiftable, fused)
        if project
        else {i for i, s in shift_vars.items() if solver.Value(s)}
    )
    return sched, shifted, info


# =============================================================================
# Emission and validation
# =============================================================================


def emit(
    g,
    start: list[int],
    shifted: set[int] | frozenset[int] = frozenset(),
    revectorized=(),
    *,
    preserve_empty_ticks: bool = False,
) -> list[dict]:
    """Materialize issue cycles and any selected arithmetic encodings."""
    fusions = verified_octets(g.ops, start, revectorized)
    replaced = {lane for lanes in fusions.values() for lane in lanes[1:]}
    if fusions and any(start[b] < start[a] + lag for (a, b), lag in g.edges.items()):
        raise ValueError("re-encoded schedule violates original lane dependencies")
    T = max(start, default=-1) + 1
    bundles: list[dict] = [collections.defaultdict(list) for _ in range(T)]
    for i, op in enumerate(g.ops):
        if i in replaced:
            continue
        b = bundles[start[i]]
        if i in fusions:
            b["valu"].append(list(op.slot))
        elif i in shifted:
            name, d, a, c = op.slot
            for k in range(VLEN):
                b["alu"].append([name, d + k, a + k, c + k])
        else:
            b[op.engine].append(list(op.slot))
    if fusions and any(len(slots) > CAP[engine] for bundle in bundles for engine, slots in bundle.items()):
        raise ValueError("re-encoded schedule exceeds physical issue capacity")
    if preserve_empty_ticks or (not all(bundles) and any(lag > 1 for lag in g.edges.values())):
        # Charge empty ticks when exact clocks or non-unit lags matter.
        return [dict(b) if b else {"alu": []} for b in bundles]
    return [dict(b) for b in bundles if b]


def validate(bundles: list[dict], seeds: int, layout: MemLayout | None = None) -> bool:
    """Run on the upstream simulator for `seeds` random inputs; compare output values."""
    layout = layout or MemLayout()
    for seed in range(1, seeds + 1):
        _, machine, ref = trace_memory(bundles, 1000 + seed, layout)
        if machine.mem[layout.val_p : layout.size] != ref[layout.val_p : layout.size]:
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("kernel", help="kernel JSON (bundles under 'instrs')")
    ap.add_argument("--graph", help="graph JSON from kernel_lift.py --save-graph-dir (else lift here)")
    ap.add_argument("--scheduler", choices=("greedy", "cpsat"), default="cpsat")
    ap.add_argument(
        "--hint",
        choices=("greedy", "original", "none"),
        default="greedy",
        help="CP-SAT warm start: greedy, the kernel's own schedule, or no hint",
    )
    ap.add_argument("--cpsat-deterministic-time", type=float, default=120.0)
    ap.add_argument("--cpsat-time-limit", type=float, default=3600.0, help="wall-clock backstop")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-cpsat-capacity-floor", action="store_true", help="ablate the head/tail capacity bound")
    ap.add_argument(
        "--cpsat-mandatory-window-floor",
        action="store_true",
        help="certify an additional bound from two-sided mandatory engine windows",
    )
    ap.add_argument(
        "--cpsat-propagate-mandatory-windows",
        action="store_true",
        help="also use saturated windows and propagate the resulting bounds through precedence",
    )
    ap.add_argument(
        "--cpsat-window-escape",
        action="store_true",
        help="tighten deadlines when one-spare-slot windows force a pair's common predecessors earlier",
    )
    ap.add_argument(
        "--project-valu-shift",
        action="store_true",
        help="allow VALU-to-ALU shifts using pooled per-tick arithmetic capacity",
    )
    ap.add_argument("--valu-shift", action="store_true", help="allow VALU->ALU shift (encoding change)")
    ap.add_argument("--revectorize-alu", action="store_true", help="allow optional re-vectorization of ALU octets")
    ap.add_argument("--target-horizon", type=int, help="upper bound on CP-SAT issue cycles")
    ap.add_argument(
        "--cpsat-price-certificate",
        type=Path,
        action="append",
        help="verify a price against the actual CP-SAT graph before search (repeatable)",
    )
    ap.add_argument(
        "--cpsat-price-cutoff-budget",
        type=int,
        default=0,
        help="also try this many conditional price cutoffs at the active horizon",
    )
    ap.add_argument("--both-headers", action="store_true", help="lift the union of seven- and eight-word header edges")
    ap.add_argument(
        "--value-deps",
        action="store_true",
        help="drop the write-after-read/write-after-write scratch edges (needs --graph): "
        "a relaxation that would need new addresses, so no kernel is emitted; reports "
        "cycles and the schedule's peak live scratch words",
    )
    ap.add_argument("--seeds", type=int, default=8, help="random inputs to validate on (0 skips validation)")
    ap.add_argument("--save-kernel", help="write the kernel JSON after validation passes or is explicitly skipped")
    ap.add_argument("--json", help="write a result summary JSON here")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args()

    if args.seeds < 0:
        ap.error("--seeds must be nonnegative")
    if args.target_horizon is not None and args.target_horizon <= 0:
        ap.error("--target-horizon must be positive")
    if args.scheduler != "cpsat" and (
        args.revectorize_alu or args.target_horizon is not None or args.cpsat_price_certificate is not None
    ):
        ap.error("re-vectorization, target horizon and price certificates require CP-SAT")
    if args.cpsat_price_cutoff_budget < 0 or (args.cpsat_price_cutoff_budget and not args.cpsat_price_certificate):
        ap.error("--cpsat-price-cutoff-budget needs a nonnegative value and a price certificate for nonzero work")
    if args.both_headers and args.graph:
        ap.error("--both-headers constructs the union graph and cannot be combined with --graph")
    certificates = []
    if args.cpsat_price_certificate:
        from scripts.research.retiming_price_certificate import Certificate

        for path in args.cpsat_price_certificate:
            try:
                certificates.append(Certificate.from_json(json.loads(path.read_text())))
            except (OSError, TypeError, KeyError, ValueError) as exc:
                ap.error(f"{path}: {exc}")
    try:
        bundles, layout = load_kernel(args.kernel)
    except ValueError as e:
        ap.error(f"{args.kernel}: {e}")
    if args.graph:
        try:
            g = load_graph(args.graph)
        except ValueError as e:
            ap.error(f"{args.graph}: {e}")
        if g.layout != layout:
            ap.error("saved graph layout does not match the supplied kernel; regenerate the graph from this kernel")
        # A saved graph carries the instructions that will actually be scheduled.
        # Verify the original cycles and slots before attributing it to this input.
        source_ops = (
            (cycle, engine, slot)
            for cycle, bundle in enumerate(bundles)
            for engine, slots in bundle.items()
            if engine != "debug"
            for slot in slots
        )
        cached_ops = ((op.cycle, op.engine, op.slot) for op in g.ops)
        if any(source != cached for source, cached in zip_longest(source_ops, cached_ops)):
            ap.error("saved graph does not match the supplied kernel's original cycles and slots")
    elif args.both_headers:
        from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape

        try:
            g = lift_tape(bundles, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
        except ValueError as exc:
            ap.error(str(exc))
    else:
        g = lift(bundles, layout)
    original = [o.cycle for o in g.ops]
    if args.value_deps:
        if not args.graph:
            ap.error("--value-deps needs --graph")
        g = value_dependency_graph(g)
    if not args.both_headers and check_schedule(g, original):
        print("the kernel's own schedule violates its lifted graph; refusing to reschedule", file=sys.stderr)
        return 2
    result = {
        "kernel": args.kernel,
        "ops": len(g.ops),
        "edges": len(g.edges),
        "original_cycles": len({c for c in original}),
    }
    t0 = time.perf_counter()
    runs = {p: greedy(g, p) for p in ("height", "original")}
    for p, s in runs.items():
        result[f"greedy_{p}_cycles"] = max(s) + 1
    best = min(runs, key=lambda p: max(runs[p]))
    gstart = runs[best]
    result["greedy_cycles"] = max(gstart) + 1
    result["greedy_priority"] = best
    result["greedy_seconds"] = round(time.perf_counter() - t0, 1)
    print(
        f"greedy: critical-path priority {result['greedy_height_cycles']} cycles, original-order priority "
        f"{result['greedy_original_cycles']} (kernel's own: {result['original_cycles']})",
        flush=True,
    )
    sched, shifted, revectorized = gstart, set(), ()
    if args.scheduler == "cpsat":
        hint = original if args.hint == "original" else gstart
        sched, shifted, info = cpsat(
            g,
            hint,
            args.cpsat_deterministic_time,
            args.cpsat_time_limit,
            args.workers,
            args.valu_shift or args.project_valu_shift,
            log=not args.quiet,
            use_capacity_floor=not args.no_cpsat_capacity_floor,
            use_mandatory_window_floor=args.cpsat_mandatory_window_floor,
            propagate_mandatory_windows=args.cpsat_propagate_mandatory_windows,
            use_window_escape=args.cpsat_window_escape,
            project_valu_shift=args.project_valu_shift,
            revectorize_alu=args.revectorize_alu,
            target_horizon=args.target_horizon,
            price_certificates=certificates,
            price_cutoff_budget=args.cpsat_price_cutoff_budget,
            use_hint=args.hint != "none",
        )
        revectorized = info.get("revectorized", ())
        result["cpsat"] = info | {
            "hint": args.hint,
            "valu_shift": args.valu_shift or args.project_valu_shift or args.revectorize_alu,
            "shifted": len(shifted),
            "deterministic_time_budget": args.cpsat_deterministic_time,
        }
        if sched is None:
            print(f"CP-SAT found no schedule: {info}")
            json.dump(result, open(args.json, "w"), indent=1) if args.json else None
            return 1
        print(
            f"CP-SAT: {max(sched) + 1} cycles, bound {info['bound']:.0f}, status {info['status']}, "
            f"dtime {info['deterministic_time']:.0f}, {info['wall_seconds']}s, shifted {len(shifted)}"
            + (f", re-vectorized {len(revectorized)}" if args.revectorize_alu else "")
            + (
                "  WARNING: CP-SAT stopped on the wall-clock limit; result depends on machine load"
                if info["hit_wall_clock"]
                else ""
            )
        )
    vals = scratch_values(g.ops)
    result["peak_live_words"] = peak_live_words(vals, sched)[0]
    result["original_peak_live_words"] = peak_live_words(vals, original)[0]
    if args.value_deps:
        result.update(cycles=max(sched) + 1, value_dependency_schedule=True)
        print(
            f"value-dependency schedule (addresses re-allocated): {result['cycles']} cycles, peak live scratch words {result['peak_live_words']} "
            f"(kernel's own schedule: {result['original_peak_live_words']}); not emitted (needs new addresses)"
        )
        if args.json:
            json.dump(result, open(args.json, "w"), indent=1)
        return 0
    if not shifted and not revectorized:
        bad = check_schedule(g, sched)
        if bad:
            print(f"INVALID schedule: {bad[:5]}", file=sys.stderr)
            return 1
    out = emit(g, sched, shifted, revectorized)
    ok = validate(out, args.seeds, layout) if args.seeds else None
    if ok is None:
        validation = "skipped"
        print(f"rescheduled: {len(out)} cycles; simulator validation SKIPPED (--seeds 0)")
    else:
        validation = "passed" if ok else "failed"
        print(
            f"rescheduled: {len(out)} cycles; simulator vs reference on {args.seeds} inputs: {'PASS' if ok else 'FAIL'}"
        )
    result.update(cycles=len(out), validated_seeds=args.seeds, valid=ok, validation=validation)
    if args.save_kernel and ok is not False:
        with open(args.save_kernel, "w") as f:
            json.dump(asdict(layout) | {"instrs": out}, f)
    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, indent=1)
    return int(ok is False)


if __name__ == "__main__":
    sys.exit(main())
