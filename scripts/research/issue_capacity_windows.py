"""Find checkable capacity-window conflicts among mandatory one-cycle issues."""

import argparse
from collections import Counter, defaultdict
from heapq import heappop, heappush
import json
from pathlib import Path


def _overload(jobs, capacity):
    """Each (earliest, latest, reference) job needs one slot at an integer tick."""
    if not jobs:
        return None
    if capacity < 0:
        raise ValueError("capacity must be nonnegative")
    if capacity == 0:
        first, last, ref = jobs[0]
        return first, last, [ref]
    jobs = sorted(jobs)
    available = []
    i = 0
    tick = jobs[0][0]
    while i < len(jobs) or available:
        if not available:
            tick = max(tick, jobs[i][0])
        while i < len(jobs) and jobs[i][0] <= tick:
            heappush(available, jobs[i][1])
            i += 1
        deadline = available[0]
        if deadline < tick:
            # Earliest-deadline scheduling has missed this deadline. Recover
            # the actual demand certificate from the input domains.
            due = sorted((job for job in jobs if job[1] <= deadline), reverse=True)
            for count, (release, _, _) in enumerate(due, start=1):
                if count > capacity * (deadline - release + 1):
                    members = sorted(j[2] for j in due if j[0] >= release)
                    return release, deadline, members
            raise AssertionError("missed deadline without a capacity-window witness")
        for _ in range(min(capacity, len(available))):
            heappop(available)
        tick += 1
    return None


def saturated_windows(jobs, capacity):
    """Yield tight windows of positive capacity with endpoints from job domains."""
    releases = defaultdict(list)
    for head, latest, _ in jobs:
        releases[head].append(latest)
    due = Counter()
    deadlines = sorted({latest for _, latest, _ in jobs})
    for first in sorted(releases, reverse=True):
        due.update(releases[first])
        required = 0
        for last in deadlines:
            required += due[last]
            if first <= last and required == capacity * (last - first + 1):
                yield first, last


def _bounds(expression, variables):
    lower = upper = expression.offset
    for i, coeff in zip(expression.vars, expression.coeffs, strict=True):
        domain = variables[i].domain
        lower += coeff * (domain[0] if coeff >= 0 else domain[-1])
        upper += coeff * (domain[-1] if coeff >= 0 else domain[0])
    return lower, upper


def _forced(literals, variables):
    for literal in literals:
        idx = literal if literal >= 0 else -literal - 1
        value = int(literal >= 0)
        domain = variables[idx].domain
        if domain[0] != value or domain[-1] != value:
            return False
    return True


def issue_capacity_windows(model):
    """Report one sufficient overload per resource using only original domain bounds.

    The certificate counts distinct cumulative entries, including multiplicity.
    Optional intervals contribute only when their guards are forced. Mixed-size
    and mixed-demand resources can still yield useful unit-issue certificates.
    """
    result = []
    for index, row in enumerate(model.constraints):
        if row.WhichOneof("constraint") != "cumulative" or not _forced(row.enforcement_literal, model.variables):
            continue
        resource = row.cumulative
        _, capacity = _bounds(resource.capacity, model.variables)
        if capacity < 0:
            continue
        jobs = []
        for ref, demand in zip(resource.intervals, resource.demands, strict=True):
            entry = model.constraints[ref]
            if not _forced(entry.enforcement_literal, model.variables):
                continue
            interval = entry.interval
            if _bounds(interval.size, model.variables) != (1, 1) or _bounds(demand, model.variables)[0] < 1:
                continue
            earliest, latest = _bounds(interval.start, model.variables)
            end_lo, end_hi = _bounds(interval.end, model.variables)
            earliest, latest = max(earliest, end_lo - 1), min(latest, end_hi - 1)
            if earliest > latest:
                raise ValueError(f"mandatory interval {ref} has inconsistent bounds")
            jobs.append((earliest, latest, ref))
        witness = _overload(jobs, capacity)
        if witness is not None:
            first, last, members = witness
            result.append(
                dict(
                    resource=row.name,
                    constraint=index,
                    first_tick=first,
                    last_tick=last,
                    capacity=capacity,
                    available_slots=capacity * (last - first + 1),
                    required_issues=len(members),
                    intervals=members,
                )
            )
    return result


def main():
    from ortools.sat import cp_model_pb2

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    args = parser.parse_args()
    model = cp_model_pb2.CpModelProto.FromString(args.model.read_bytes())
    print(json.dumps(issue_capacity_windows(model), indent=2))


if __name__ == "__main__":
    main()
