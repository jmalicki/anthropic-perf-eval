"""Propagate fully occupied resource windows before solving a fixed layout."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

import numpy as np
from ortools.sat.python import cp_model

from open_fixed_layout import physical_graph
from order_encoding import replay_dates
from problem import SLOT_LIMITS
from scripts.kernel_lift import condense
from verify_endpoint_windows import check


def _ranges(domains, indices):
    return [(i, (domains[i] & -domains[i]).bit_length() - 1, domains[i].bit_length() - 1) for i in indices]


def _initial_domains(windows, horizon, count):
    bounds = [(windows[i][0], horizon - 1 - windows[i][1]) for i in range(count)]
    if any(lo < 0 or lo > hi for lo, hi in bounds):
        raise ValueError("inconsistent initial issue windows")
    return [(1 << (hi + 1)) - (1 << lo) for lo, hi in bounds]


def _window_slack(endpoints, horizon, capacity):
    counts = np.zeros((horizon, horizon), dtype=np.int64)
    for _, release, deadline in endpoints:
        counts[release, deadline] += 1
    demand = counts[::-1, :].cumsum(axis=0)[::-1, :].cumsum(axis=1)
    dates = np.arange(horizon)
    slots = (dates - dates[:, None] + 1) * capacity
    return demand, slots


def _issue_ports(graph):
    ports = defaultdict(list)
    for op in graph.ops:
        ports[op.engine].append(op.index)
    return ports


def hall_domains(graph, windows, horizon, capacities, *, assume=None):
    """Return a necessary date domain per issue, or a reproducible contradiction."""
    mask = (1 << horizon) - 1
    domains = _initial_domains(windows, horizon, graph.n)
    if assume is not None:
        issue, cut, early = assume
        early_mask = (1 << (cut + 1)) - 1
        domains[issue] &= early_mask if early else ~early_mask
        if not domains[issue]:
            raise ValueError("expected a nonempty split branch")
    components = condense(graph)
    order = {i: rank for rank, group in enumerate(components.order) for i in components.members[group]}
    edges = sorted(graph.edges.items(), key=lambda edge: (order[edge[0][0]], edge[0]))
    if any(order[a] >= order[b] for (a, b), _ in edges):
        raise ValueError("endpoint propagation expects an acyclic physical graph")
    ports = _issue_ports(graph)
    rounds = []
    while True:
        before = domains.copy()
        intervals = []
        initial_count = sum(d.bit_count() for d in domains)
        for name, jobs in ports.items():
            endpoints = _ranges(domains, jobs)
            demand, space = _window_slack(endpoints, horizon, capacities[name])
            for first, last in np.argwhere((demand >= space) & (space > 0)):
                first, last = int(first), int(last)
                slots = capacities[name] * (last - first + 1)
                hit = [i for i, start, end in endpoints if first <= start <= end <= last]
                if len(hit) != int(demand[first, last]):
                    raise ValueError("mismatched Hall count")
                if len(hit) > slots:
                    return None, {
                        "rounds": rounds,
                        "last_intervals": intervals,
                        "conflict": {"engine": name, "interval": [first, last], "slots": slots, "jobs": hit},
                    }
                forbidden = (1 << (last + 1)) - (1 << first)
                intervals.append([name, first, last])
                for i, start, end in endpoints:
                    if start < first or end > last:
                        domains[i] &= ~forbidden
        hall_total = sum(d.bit_count() for d in domains)
        if (empty := next((i for i, d in enumerate(domains) if not d), None)) is not None:
            return None, {"rounds": rounds, "last_intervals": intervals, "conflict": {"hall_empty_job": empty}}
        for (a, b), lag in edges:
            release = (domains[a] & -domains[a]).bit_length() - 1 + lag
            domains[b] &= mask & ~((1 << release) - 1)
            if not domains[b]:
                return None, {
                    "rounds": rounds,
                    "last_intervals": intervals,
                    "conflict": {"forward_empty_job": b, "from": a},
                }
        for (a, b), lag in reversed(edges):
            deadline = domains[b].bit_length() - 1 - lag
            domains[a] &= (1 << max(deadline + 1, 0)) - 1
            if not domains[a]:
                return None, {
                    "rounds": rounds,
                    "last_intervals": intervals,
                    "conflict": {"backward_empty_job": a, "from": b},
                }
        rounds.append(
            {
                "saturated_intervals": intervals,
                "removed_by_hall": initial_count - hall_total,
                "removed_by_precedence": hall_total - sum(d.bit_count() for d in domains),
            }
        )
        if domains == before:
            return domains, {"rounds": rounds}


def consequential_split(graph, windows, horizon, capacities):
    """Choose one threshold crossed by an outsider of a near-full interval."""
    domains = _initial_domains(windows, horizon, graph.n)
    degree = defaultdict(int)
    for before, after in graph.edges:
        degree[before] += 1
        degree[after] += 1
    best = None
    for name, jobs in _issue_ports(graph).items():
        endpoints = _ranges(domains, jobs)
        demand, space = _window_slack(endpoints, horizon, capacities[name])
        slack = space - demand
        minimum_work = 2 * capacities[name]
        relevant = (slack > 0) & (demand >= minimum_work)
        for gap in np.unique(slack[relevant]):
            if best is not None and gap > best[0][0]:
                break
            for first, last in np.argwhere(relevant & (slack == gap)):
                first, last = int(first), int(last)
                for issue, release, deadline in endpoints:
                    for cut in (first - 1, last):
                        if not (release <= cut < deadline and deadline >= first and release <= last):
                            continue
                        score = (
                            int(gap),
                            -degree[issue],
                            -int(demand[first, last]),
                            max(cut - release, deadline - cut - 1),
                            issue,
                        )
                        candidate = (
                            score,
                            issue,
                            cut,
                            name,
                            first,
                            last,
                            int(demand[first, last]),
                            int(space[first, last]),
                        )
                        if best is None or candidate < best:
                            best = candidate
            if best is not None and gap >= best[0][0]:
                break
    return None if best is None else best[1:]


def solve(graph, domains, horizon, budget, *, split=None):
    model = cp_model.CpModel()

    def clock_domain(dates):
        return cp_model.Domain.from_values([tick for tick in range(horizon) if dates & (1 << tick)])

    starts = [model.new_int_var_from_domain(clock_domain(dates), f"issue_{i}") for i, dates in enumerate(domains)]
    split_rows = 0
    if split is not None:
        issue, cutoff, early_domains, late_domains = split
        early = model.new_bool_var("early_branch")
        model.add(starts[issue] <= cutoff).only_enforce_if(early)
        model.add(starts[issue] > cutoff).only_enforce_if(~early)
        for polarity, branch in ((early, early_domains), (~early, late_domains)):
            for i, dates in enumerate(branch):
                if dates != domains[i] and i != issue:
                    model.add_linear_expression_in_domain(starts[i], clock_domain(dates)).only_enforce_if(polarity)
                    split_rows += 1
    for (before, after), lag in graph.edges.items():
        model.add(starts[after] >= starts[before] + lag)
    ports = defaultdict(list)
    for op in graph.ops:
        ports[op.engine].append(model.new_fixed_size_interval_var(starts[op.index], 1, "slot"))
    for name, slots in ports.items():
        model.add_cumulative(slots, [1] * len(slots), SLOT_LIMITS[name])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    return (
        [solver.value(clock) for clock in starts] if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        {
            "status": solver.status_name(status),
            "deterministic_time": solver.response_proto.deterministic_time,
            "branches": solver.num_branches,
            "conflicts": solver.num_conflicts,
            "dates": sum(d.bit_count() for d in domains),
            "variables": len(model.proto.variables),
            "rows": len(model.proto.constraints),
            "guarded_date_rows": split_rows,
        },
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tape", type=Path)
    p.add_argument("horizons", nargs="+", type=int)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--budget", type=float, default=2)
    p.add_argument("--split", action="store_true", help="try one complementary near-full Hall split")
    p.add_argument("--proof-only", action="store_true")
    args = p.parse_args()
    source = json.loads(args.tape.read_bytes())
    graph = physical_graph(source)
    proof, windows = check(source, include_windows=True)
    args.out.mkdir(exist_ok=False)
    print(json.dumps({"source_window_proof": proof, "issues": graph.n, "edges": len(graph.edges)}), flush=True)
    for horizon in args.horizons:
        domains, propagation = hall_domains(graph, windows, horizon, SLOT_LIMITS)
        print(json.dumps({"horizon": horizon, "propagation": propagation}), flush=True)
        if domains is None:
            continue
        conditional = None
        if args.split:
            split = consequential_split(graph, windows, horizon, SLOT_LIMITS)
            if split is not None:
                issue, cut, resource, first, last, compulsory, slots = split
                print(
                    json.dumps(
                        {
                            "horizon": horizon,
                            "split": [issue, cut],
                            "interval": [resource, first, last],
                            "jobs": compulsory,
                            "slots": slots,
                        }
                    ),
                    flush=True,
                )
                feasible_branches = []
                for early in (True, False):
                    branch, evidence = hall_domains(graph, windows, horizon, SLOT_LIMITS, assume=(issue, cut, early))
                    print(json.dumps({"horizon": horizon, "early": early, "propagation": evidence}), flush=True)
                    if branch is not None:
                        feasible_branches.append(branch)
                if not feasible_branches:
                    continue
                # Join the branch domains to retain both cases if neither refutes.
                domains = [0] * graph.n
                for branch in feasible_branches:
                    domains = [a | b for a, b in zip(domains, branch, strict=True)]
                if len(feasible_branches) == 2:
                    conditional = (issue, cut, *feasible_branches)
        if args.proof_only:
            continue
        dates, result = solve(graph, domains, horizon, args.budget, split=conditional)
        if dates is not None:
            result.update(replay_dates(source, graph, dates, horizon, args.out))
        print(json.dumps({"horizon": horizon, **result}), flush=True)


if __name__ == "__main__":
    main()
