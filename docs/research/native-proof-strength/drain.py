"""Certify a three-clock arithmetic drain on the native CP-SAT model."""

import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import (
    CAPACITY,
    WEIGHT,
    WEIGHTED_CAPACITY,
    boolean_index,
    close_bounds,
    max_credit,
    objective_cap,
    read_model,
    require,
    resource_issues,
    tighten,
)

FLOW = "cumul_flow"
PROBE_WEIGHTS = {**WEIGHT, FLOW: 8}
PROBE_CAPACITY = WEIGHTED_CAPACITY + PROBE_WEIGHTS[FLOW]


def flow_issues(model):
    """Check the unit-flow resource needed by the conditional energy probes."""
    resources = [row for row in model.constraints if row.name == FLOW]
    require(len(resources) == 1, "expected one flow cumulative")
    resource = resources[0]
    require(
        resource.HasField("cumulative") and not resource.enforcement_literal, "expected unconditional flow capacity"
    )
    cumulative = resource.cumulative
    cap = cumulative.capacity
    require(not cap.vars and not cap.coeffs and cap.offset == 1, "expected one flow issue per clock")
    seen = set()
    out = []
    for index, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
        require(0 <= index < len(model.constraints) and index not in seen, "invalid or repeated flow interval")
        seen.add(index)
        require(not demand.vars and not demand.coeffs and demand.offset == 1, "expected a unit flow demand")
        row = model.constraints[index]
        require(row.HasField("interval") and len(row.enforcement_literal) <= 1, "unsupported flow presence")
        guard = row.enforcement_literal[0] if row.enforcement_literal else None
        if guard is not None:
            boolean_index(model, guard)
        start, end, size = row.interval.start, row.interval.end, row.interval.size
        require(
            len(start.vars) == 1
            and 0 <= start.vars[0] < len(model.variables)
            and list(start.coeffs) == [1]
            and start.offset == 0
            and list(end.vars) == list(start.vars)
            and list(end.coeffs) == [1]
            and end.offset == 1
            and not size.vars
            and not size.coeffs
            and size.offset == 1,
            "expected a unit flow interval with end equal to start plus one",
        )
        out.append((index, FLOW, start.vars[0], guard))
    return out


def store_paths(core, stores, ordinary, guarded, horizon):
    """Map each eligible issue to mandatory store clocks and proved delays."""
    result = defaultdict(dict)
    for store in stores:
        if store.deadline < horizon - 2:
            continue
        # Distances greater than three need not be distinguished: they place
        # the store outside the drain no matter which of its clocks is used.
        distance = {store.start: 0}
        queue = deque([store.start])
        while queue:
            target = queue.popleft()
            for source, lag in ordinary.get(target, ()):
                if lag < 0:
                    continue
                proved = min(3, distance[target] + lag)
                if proved > distance.get(source, -1):
                    distance[source] = proved
                    queue.append(source)
        conditioned = {}
        for target, tail in distance.items():
            for literal, terms in guarded.get(target, {}).items():
                for source, lag in terms:
                    if lag < 0:
                        continue
                    key = (literal, source)
                    conditioned[key] = max(conditioned.get(key, -1), min(3, tail + lag))
        for issue in core:
            proved = max(distance.get(issue.start, -1), conditioned.get((issue.guard, issue.start), -1))
            if proved > 0:
                result[issue.interval][store.start] = proved
    return result


def complement_rules(guarded):
    rules = {}
    for target, arms in guarded.items():
        pairs = [(terms, arms[~lit]) for lit, terms in arms.items() if lit >= 0 and ~lit in arms]
        if pairs:
            rules[target] = pairs
    return rules


def active_bounds(issue, bounds, conditional, n):
    _, _, clock, guard = issue
    arm = conditional.get(guard, {})
    return (
        max(bounds[clock], arm.get(clock, bounds[clock])),
        -max(bounds[n + clock], arm.get(n + clock, bounds[n + clock])),
    )


def probe_start(model, clock, horizon, closed, ordinary, pairs, guarded, issues):
    """Try the unguarded assumption start >= H-3 and find an energy contradiction."""
    n = len(model.variables)
    assumed = closed.copy()
    assumed[clock] = max(assumed[clock], horizon - 3)
    record = {"clock": clock, "variable": model.variables[clock].name, "assumed_release": horizon - 3}
    if assumed[clock] > -assumed[n + clock]:
        return record | {"reason": "empty assumed clock hull"}
    try:
        closed_probe = close_bounds(assumed, ordinary, pairs)
    except ValueError as error:
        if not str(error).startswith("empty variable hull during closure"):
            raise
        return record | {"reason": str(error)}

    conditional = defaultdict(dict)
    for target, arms in guarded.items():
        for literal, terms in arms.items():
            conditional[literal][target] = max(closed_probe[source] + lag for source, lag in terms)

    reports = []
    for begin in range(horizon - 3, horizon):
        available = PROBE_CAPACITY * (horizon - begin)
        charge = Counter()
        for issue in issues:
            release, deadline = active_bounds(issue, closed_probe, conditional, n)
            if release >= begin and deadline < horizon:
                _, resource, _, guard = issue
                charge[guard] += PROBE_WEIGHTS[resource]
        switches = {(lit if lit >= 0 else ~lit) for lit in charge if lit is not None}
        mandatory = charge[None] + sum(min(charge[lit], charge[~lit]) for lit in switches)
        if mandatory > available:
            reports.append(
                {
                    "reason": "conditional resource energy",
                    "interval": [begin, horizon],
                    "required": mandatory,
                    "available": available,
                    "deficit": mandatory - available,
                }
            )
    require(bool(reports), f"could not prove {record['variable']} impossible in the drain")
    return record | max(reports, key=lambda row: row["deficit"])


def drain_bound(model, horizon, bounds, ordinary, guarded, conditional, *, include_owner_credits=False):
    arithmetic = []
    stores = []
    issues = resource_issues(model, bounds, conditional)
    for issue in issues:
        if issue.resource in WEIGHT:
            arithmetic.append(issue)
        else:
            stores.append(issue)
    require(
        bool(stores)
        and len({issue.start for issue in stores}) == len(stores)
        and all(issue.guard is None and 0 <= issue.release <= issue.deadline < horizon for issue in stores),
        "expected mandatory, distinct store clocks proven inside the horizon",
    )
    charge = Counter()
    for issue in arithmetic:
        if issue.guard is not None:
            charge[issue.guard] += WEIGHT[issue.resource]
    switches = {lit for lit in charge if lit >= 0 and charge[lit] > 0 and charge[lit] == charge[~lit]}
    core = [issue for issue in arithmetic if issue.guard is None or boolean_index(model, issue.guard) in switches]
    require(
        bool(core) and all(0 <= issue.release <= issue.deadline <= horizon - 2 for issue in core),
        "expected every core interval directly bounded in [0, horizon-2]",
    )
    eligible = [issue for issue in core if issue.deadline >= horizon - 3]
    owners = store_paths(eligible, stores, ordinary, guarded, horizon)

    flow = flow_issues(model)
    require(
        not ({row[0] for row in flow} & {issue.interval for issue in issues}), "flow interval also appears elsewhere"
    )
    probe_issues = [(issue.interval, issue.resource, issue.start, issue.guard) for issue in arithmetic] + flow
    unowned = sorted({issue.start for issue in eligible if not owners[issue.interval]})
    pairs = complement_rules(guarded)
    exclusions = [
        probe_start(model, start, horizon, bounds, ordinary, pairs, guarded, probe_issues) for start in unowned
    ]
    remaining = [issue for issue in eligible if owners[issue.interval] and issue.start not in unowned]
    require(
        all(len(owners[issue.interval]) == 1 for issue in remaining),
        "each remaining drain interval needs exactly one proved mandatory store owner",
    )

    # Allocate an eligible interval to its unique owner. A hypothetical owner
    # at clock t admits an issue only if some available clock is <= t - lag.
    # Giving the most optimistic two owners to each clock relaxes both the
    # exact store placements and the correlation between different guards.
    stores_by_start = {issue.start: issue for issue in stores}
    limits = {}
    for tick in (horizon - 2, horizon - 1):
        credits = defaultdict(Counter)
        for issue in remaining:
            ((owner, lag),) = owners[issue.interval].items()
            store = stores_by_start[owner]
            if store.release <= tick <= store.deadline and max(issue.release, horizon - 3) <= tick - lag:
                credits[owner][issue.guard] += WEIGHT[issue.resource]
        values = sorted((max_credit(bucket, switches) for bucket in credits.values()), reverse=True)
        limits[str(tick)] = {
            "owner_credit_histogram": dict(sorted(Counter(values).items())),
            "store_capacity": CAPACITY["cumul_store"],
            "arithmetic_upper": sum(values[: CAPACITY["cumul_store"]]),
        }
        if include_owner_credits:
            limits[str(tick)]["owner_credits"] = {
                owner: max_credit(bucket, switches) for owner, bucket in credits.items()
            }
    return {
        "balanced_boolean_switches": len(switches),
        "potential_core_intervals": len(core),
        "required_arithmetic_lanes": sum(
            WEIGHT[issue.resource] for issue in core if issue.guard is None or issue.guard >= 0
        ),
        "interval": [horizon - 3, horizon],
        "mandatory_store_intervals": len(stores),
        "initial_drain_candidate_intervals": len(eligible),
        "owned_drain_candidate_intervals": len(remaining),
        "conditional_exclusions": exclusions,
        "store_clock_limits": limits,
        "three_clock_arithmetic_upper": sum(row["arithmetic_upper"] for row in limits.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, help="raw or gzip-compressed CpModelProto")
    parser.add_argument("--horizon", type=int, required=True, help="inclusive makespan cap")
    args = parser.parse_args()
    require(args.horizon >= 3, "horizon must include a three-clock drain")
    raw = read_model(args.model)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    objective = objective_cap(model, args.horizon)
    _, _, bounds, ordinary, guarded, conditional = tighten(model)
    require(-bounds[len(model.variables) + objective] <= args.horizon, "makespan cap not enforced")
    report = drain_bound(model, args.horizon, bounds, ordinary, guarded, conditional)
    print(
        json.dumps(
            {"source_sha256": hashlib.sha256(raw).hexdigest(), "horizon": args.horizon, **report}, sort_keys=True
        )
    )


if __name__ == "__main__":
    main()
