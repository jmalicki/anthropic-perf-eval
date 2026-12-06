"""Verify a cross-engine window bound on an audited mandatory retiming graph."""

from collections import defaultdict
from heapq import heapify, heappop, heappush

from scripts.kernel_lift import CAP, asap, condense, heights
from scripts.research.issue_capacity_windows import _overload
from scripts.research.retiming_windows import price_issue_domains


def _incoming_lags(groups, root):
    distances = {root: 0}
    for current in reversed(groups.order):
        if current not in distances:
            continue
        for parent, lag in groups.preds[current]:
            distances[parent] = max(distances.get(parent, -1), distances[current] + lag)
    return distances


def _operations(graph, values):
    if any(type(i) is not int or not 0 <= i < graph.n for i in values) or len(set(values)) != len(values):
        raise ValueError("expected distinct operation IDs in graph order")
    return values


def verify_window_escape(graph, proof):
    """Prove that a left escape from a resource window overloads another port's prefix."""
    horizon = proof["horizon"]
    primary, first, last = proof["tight_window"]
    secondary, prefix_last = proof["prefix"]
    if any(type(i) is not int for i in (horizon, first, last, prefix_last)):
        raise ValueError("horizon and window endpoints must be integers")
    if primary not in CAP or secondary not in CAP or not 0 <= prefix_last < first <= last < horizon:
        raise ValueError("invalid issue engine or window endpoints")
    groups = condense(graph)
    early = asap(graph, groups)
    late = [horizon - tail for tail in heights(graph, groups)]
    inside = sum(op.engine == primary and first <= early[i] <= late[i] <= last for i, op in enumerate(graph.ops))
    capacity = CAP[primary] * (last - first + 1)
    escapes = _operations(graph, proof["escape_issues"])
    if not 0 <= capacity - inside < len(escapes):
        raise ValueError("no issue is compelled to escape the main window")
    for op in escapes:
        if not (graph.ops[op].engine == primary and early[op] < first <= late[op] <= last):
            raise ValueError(f"escape issue {op} cannot be used to charge the prefix")
    required_lag = first - 1 - prefix_last
    paths = [_incoming_lags(groups, groups.group[escape]) for escape in escapes]
    charged = _operations(graph, proof["common_predecessors"])
    if len(charged) <= CAP[secondary] * (prefix_last + 1):
        raise ValueError("prefix does not exceed capacity")
    for op in charged:
        if graph.ops[op].engine != secondary or any(path.get(groups.group[op], -1) < required_lag for path in paths):
            raise ValueError(f"issue {op} is not required in the prefix by every escape")
    return {
        "proved_bound": horizon + 1,
        "tight_window_issues": inside,
        "tight_window_capacity": capacity,
        "prefix_issues": len(charged),
        "prefix_capacity": CAP[secondary] * (prefix_last + 1),
        "common_lags": [[path[groups.group[op]] for path in paths] for op in charged],
    }


def _one_spare_windows(jobs, capacity):
    """Scan release/deadline breakpoints with a linear-size calendar row."""
    import numpy as np

    releases = defaultdict(list)
    for first, last, _ in jobs:
        releases[first].append(last)
    deadlines = np.array(sorted({last for _, last, _ in jobs}), dtype=np.int64)
    column = {int(last): k for k, last in enumerate(deadlines)}
    due = np.zeros(len(deadlines), dtype=np.int64)
    for first in sorted(releases, reverse=True):
        for last in releases[first]:
            due[column[last]] += 1
        work = np.cumsum(due)
        slack = capacity * (deadlines - first + 1) - work
        for last in deadlines[(deadlines >= first) & (work > 0) & (slack == 1)]:
            yield first, int(last)


def _best_two_paths(groups, escapes, position):
    """Retain the two longest paths to distinct escapes from each ancestor."""

    def keep(paths, escape, distance):
        paths[escape] = max(paths.get(escape, -1), distance)
        if len(paths) > 2:
            paths.pop(min(paths, key=lambda op: (paths[op], -op)))

    candidates = {}
    for op in escapes:
        group = groups.group[op]
        keep(candidates.setdefault(group, {}), op, 0)
    pending = [(-position[group], group) for group in candidates]
    heapify(pending)
    while pending:
        _, group = heappop(pending)
        # A discarded escape already has two distinct paths at least as long
        # through this same group, so no predecessor needs it in its top two.
        strongest = sorted(candidates[group].items(), key=lambda item: (-item[1], item[0]))[:2]
        yield group, strongest
        for parent, lag in groups.preds[group]:
            if parent not in candidates:
                candidates[parent] = {}
                heappush(pending, (-position[parent], parent))
            for escape, distance in strongest:
                keep(candidates[parent], escape, lag + distance)


def infer_window_escapes(graph, groups, earliest, latest, *, excluded=()):
    """Tighten mandatory issue deadlines implied by windows with one free slot.

    Each accepted pair has two distinct mandatory issues that cannot escape
    to the right. At least one leaves to the left. A common ancestor must
    precede whichever leaves, by at least the shorter of the two path lags.
    Borrowing either issue's deadline from a wider horizon is unsound, so
    callers apply these bounds only within the supplied domains.
    """
    excluded = set(excluded)
    engines = defaultdict(list)
    for i, op in enumerate(graph.ops):
        if i not in excluded:
            engines[op.engine].append(i)
    position = {group: k for k, group in enumerate(groups.order)}
    counts = dict(rounds=0, deadlines=0, windows=0)
    while True:
        for op, (low, high) in enumerate(zip(earliest, latest, strict=True)):
            if low > high:
                return earliest, latest, counts | {"conflict": {"op": op, "earliest": low, "latest": high}}
        cuts = {}
        for engine, members in engines.items():
            jobs = [(earliest[i], latest[i], i) for i in members]
            cap = CAP[engine]
            if conflict := _overload(jobs, cap):
                first, last, operations = conflict
                return (
                    earliest,
                    latest,
                    counts | {"conflict": {"engine": engine, "first": first, "last": last, "operations": operations}},
                )
            for first, last in _one_spare_windows(jobs, cap):
                escapes = [i for low, high, i in jobs if low < first <= high <= last]
                if len(escapes) < 2:
                    continue
                counts["windows"] += 1
                for group, paths in _best_two_paths(groups, escapes, position):
                    if len(paths) < 2:
                        continue
                    op = groups.members[group][0]
                    deadline = first - 1 - paths[-1][1]
                    if deadline < cuts.get(op, latest[op]):
                        cuts[op] = deadline
        if not cuts:
            return earliest, latest, counts
        counts["rounds"] += 1
        counts["deadlines"] += len(cuts)
        earliest, latest = price_issue_domains(
            groups,
            earliest,
            latest,
            [dict(operations=[op], at_or_before=True, tick=date) for op, date in cuts.items()],
        )


def window_escape_domains(graph, groups, earliest, latest, tails, lower, horizon, *, excluded=()):
    """Return a makespan floor, unconditional deadlines and one guarded set of deadlines."""
    probes = []

    def probe(target):
        base = [min(hi, target - tail) for hi, tail in zip(latest, tails, strict=True)]
        _, tightened, evidence = infer_window_escapes(graph, groups, earliest, base, excluded=excluded)
        probes.append(evidence | {"horizon": target})
        return base, tightened, "conflict" in evidence

    guarded = []
    while lower <= horizon:
        base, tightened, impossible = probe(lower)
        if impossible:
            lower += 1
            continue
        if lower == horizon:
            latest = tightened
        else:
            guarded = [(i, hi) for i, hi in enumerate(tightened) if hi < base[i]]
            _, latest, impossible = probe(horizon)
            if impossible:
                lower = horizon + 1
        break
    return lower, latest, guarded, probes
