"""Decide fixed cursor-layout horizons with time-indexed physical issues."""

import argparse
from collections import defaultdict
from dataclasses import asdict, replace
import hashlib
from itertools import product
import json
from pathlib import Path

from ortools.sat.python import cp_model

from enumerate_timing import representatives
from scripts.kernel_lift import CAP, check_schedule, condense
from scripts.research.fixed_instruction_control import check_identity
from scripts.research.retiming_endpoint_proof import prune_endpoints, weighted_paths
from scripts.research.window_escape import infer_window_escapes
from scripts.reschedule_kernel import emit
from solve import Lower, replay
from timing import startup_floor, window_bound


def endpoint_lags(graph, inbound):
    """Charge compulsory resource work between a common ancestor and successor."""
    extra = {}
    for v, ancestors in inbound.items():
        for u, original in ancestors.items():
            between = defaultdict(list)
            for job, right in ancestors.items():
                left = inbound[job].get(u)
                if left is not None:
                    between[graph.ops[job].engine].append((left, right))
            best = original
            for engine, spans in between.items():
                cap = CAP[engine]
                for a, b in product({p[0] for p in spans}, {p[1] for p in spans}):
                    use = sum(left >= a and right >= b for left, right in spans)
                    if use:
                        best = max(best, a + b + (use + cap - 1) // cap - 1)
            if best > original:
                extra[u, v] = best
    return extra


def interchangeable(graph, inbound, outgoing):
    """Quotient only individual issues with identical weighted graph neighbors."""
    by_class = defaultdict(list)
    direct_pred = defaultdict(dict)
    for (u, v), delay in graph.edges.items():
        direct_pred[v][u] = delay
    for op in graph.ops:
        i = op.index
        key = (op.engine, tuple(sorted(direct_pred[i].items())), tuple(sorted(outgoing[i].items())))
        by_class[key].append(i)
    groups = [ids for ids in by_class.values() if len(ids) > 1]
    assert all(a not in inbound[b] for ids in groups for a, b in zip(ids, ids[1:]))
    return groups


class Calendar:
    def __init__(self, graph, earliest, latest):
        self.model = cp_model.CpModel()
        self.earliest = earliest
        self.latest = latest
        by_port = defaultdict(list)
        self.before = []
        self.issue = []
        for op in graph.ops:
            i = op.index
            self.before.append({t: self.model.new_bool_var(f"before_{i}_{t}") for t in range(earliest[i], latest[i])})
            issue = {t: self.model.new_bool_var(f"issue_{i}_{t}") for t in range(earliest[i], latest[i] + 1)}
            for t, at in issue.items():
                # A unique rise in the deadline literals selects the issue clock.
                self.model.add(self.at_most(i, t) - self.at_most(i, t - 1) == at)
                by_port[op.engine, t].append(at)
            self.issue.append(issue)
        for (engine, _), issues in by_port.items():
            if len(issues) > CAP[engine]:
                if CAP[engine] == 1:
                    self.model.add_at_most_one(issues)
                else:
                    self.model.add(sum(issues) <= CAP[engine])

    def at_most(self, op, tick):
        if tick < self.earliest[op]:
            return 0
        if tick >= self.latest[op]:
            return 1
        return self.before[op][tick]

    def edge(self, u, v, delay):
        for t in range(self.earliest[v], self.latest[v] + 1):
            later = self.at_most(v, t)
            earlier = self.at_most(u, t - delay)
            if not isinstance(earlier, int) or earlier != 1:
                self.model.add_implication(later, earlier)

    def pin(self, dates):
        for options, tick in zip(self.issue, dates, strict=True):
            self.model.add(options[tick] == 1)

    def dates(self, solver):
        return [next(t for t, issue in options.items() if solver.value(issue)) for options in self.issue]

    def statistics(self):
        return {
            "issue_literals": sum(len(ticks) for ticks in self.issue),
            "deadline_literals": sum(len(ticks) for ticks in self.before),
        }


class IntervalCalendar:
    def __init__(self, graph, earliest, latest):
        self.model = cp_model.CpModel()
        self.clocks = [
            self.model.new_int_var(lo, hi, f"clock{i}") for i, (lo, hi) in enumerate(zip(earliest, latest, strict=True))
        ]
        by_port = defaultdict(list)
        for op in graph.ops:
            by_port[op.engine].append(
                self.model.new_fixed_size_interval_var(self.clocks[op.index], 1, f"issue{op.index}")
            )
        for engine, intervals in by_port.items():
            self.model.add_cumulative(intervals, [1] * len(intervals), CAP[engine])

    def edge(self, u, v, delay):
        self.model.add(self.clocks[v] >= self.clocks[u] + delay)

    def pin(self, dates):
        for var, tick in zip(self.clocks, dates, strict=True):
            self.model.add(var == tick)

    def dates(self, solver):
        return [solver.value(t) for t in self.clocks]

    def statistics(self):
        return {"integer_clocks": len(self.clocks)}


def closure(lower, graph, modes, horizon, cuts, encoding, singleton, symmetry=True):
    inbound, outgoing = weighted_paths(graph)
    extra = endpoint_lags(graph, inbound) if cuts else {}
    releases = {i: startup_floor(modes, stage) for i, stage in lower.query_reads.items()}
    edges = graph.edges | extra
    floor, head, tail = window_bound(graph, edges, {}, releases)
    augmented = replace(graph, edges=edges)
    low, high, windows = infer_window_escapes(augmented, condense(augmented), head, [horizon - 1 - t for t in tail])
    row = {"window_escape": windows, "floor": floor, "endpoint_lags": len(extra)}
    if "conflict" in windows:
        return None, row | {"status": "INFEASIBLE"}
    if singleton:
        low, high, row["singleton"] = prune_endpoints(augmented, low, high)
        if "conflict" in row["singleton"]:
            return None, row | {"status": "INFEASIBLE"}
    calendar = (Calendar if encoding == "indexed" else IntervalCalendar)(graph, low, high)
    groups = interchangeable(graph, inbound, outgoing) if symmetry else []
    for (u, v), delay in edges.items():
        calendar.edge(u, v, delay)
    for ids in groups:
        for a, b in zip(ids, ids[1:]):
            calendar.edge(a, b, 0)
    return calendar, row | {"interchangeable_groups": len(groups)} | calendar.statistics()


def run(layout, horizon, budget, output, cuts, encoding, singleton, pinned=None):
    lower = Lower()
    graph = lower.lower(layout)
    calendar, row = closure(
        lower, graph, tuple(layout.modes), horizon, cuts, encoding, singleton, symmetry=pinned is None
    )
    row.update(
        horizon=horizon, budget=budget, layout=asdict(layout), cuts=cuts, encoding=encoding, pinned=pinned is not None
    )
    if calendar is None:
        row["deterministic_time"] = 0
        return row
    if pinned is not None:
        reference = json.loads(pinned.read_text())
        check_identity(lower.code, reference)
        clocks = {(e, tuple(op)): t for t, bundle in enumerate(reference) for e, ops in bundle.items() for op in ops}
        dates = [clocks[e, tuple(ops[0])] for bundle in lower.code for e, ops in bundle.items()]
        assert not check_schedule(graph, dates)
        calendar.pin(dates)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(calendar.model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(solver.response_stats())
    row.update(
        status=solver.status_name(status),
        deterministic_time=solver.response_proto.deterministic_time,
        conflicts=solver.num_conflicts,
        branches=solver.num_branches,
    )
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        days = calendar.dates(solver)
        assert not check_schedule(graph, days)
        code = emit(graph, days)
        check_identity(lower.code, code)
        tape = (json.dumps(code, separators=(",", ":"), sort_keys=True) + "\n").encode()
        output.write_bytes(tape)
        row.update(tape_sha256=hashlib.sha256(tape).hexdigest(), physical=replay(layout, code))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--horizon", type=int, default=33)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--signature", type=int, action="append")
    parser.add_argument("--no-endpoint-lags", action="store_true")
    parser.add_argument("--encoding", choices=("indexed", "interval"), default="indexed")
    parser.add_argument("--singleton", action="store_true")
    parser.add_argument("--pinned", type=Path)
    args = parser.parse_args()
    _, layouts = representatives("rank")
    path = Path(__file__).with_name("timing-receipt.json")
    source = json.loads(path.read_text())["enumerated_horizons"]["33"]["families"]["rank"]["searched"]
    ordinals = args.signature or [row["signature_ordinal"] for row in source if row["status"] == "UNKNOWN"]
    if (args.pinned and len(ordinals) != 1) or any(not 0 <= i < len(layouts) for i in ordinals):
        parser.error("expected valid rank-signature IDs and a single ID for a pinned tape")
    if args.horizon < 1 or args.budget <= 0:
        parser.error("horizon and deterministic budget must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    rows = {}
    for i in ordinals:
        rows[i] = run(
            layouts[i],
            args.horizon,
            args.budget,
            args.output / f"rank-{i}.json",
            not args.no_endpoint_lags,
            args.encoding,
            args.singleton,
            args.pinned,
        )
        (args.output / "receipt.json").write_text(json.dumps(rows, indent=2) + "\n")
        print(i, rows[i]["status"], rows[i]["deterministic_time"], flush=True)


if __name__ == "__main__":
    main()
