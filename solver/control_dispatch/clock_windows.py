"""Check conditional clock bounds with difference paths and mandatory capacity."""

from collections import defaultdict

from .boundary import longest


def calendars(arm, horizon, model_horizon):
    """Bound issue clocks by the model horizon and the conditional finish."""
    releases = [max(0, r) for r in arm.release]
    latest = [min(model_horizon - 1, horizon - t) for t in arm.tail]
    for i, upper in arm.graph.latest:
        latest[i] = min(latest[i], upper)
    return releases, latest


def close_paths(arm, releases, latest):
    return (
        longest(arm.graph.edges, releases),
        [-date for date in longest(arm.graph.edges, [-u for u in latest], reverse=True)],
    )


def engine_issues(arm, capacities):
    """Combine every demand the issue contributes to each declared resource."""
    resources = defaultdict(dict)
    for i, demands in enumerate(arm.graph.demands):
        for engine, units in demands:
            if type(units) is not int or units < 0 or type(capacities[engine]) is not int or capacities[engine] < 0:
                raise ValueError("capacity and demand must be nonnegative integers")
            if units:
                resources[engine][i] = resources[engine].get(i, 0) + units
    return resources


def mandatory_windows(resources, capacities, releases, latest):
    """Yield full or overloaded windows, smallest intervals first."""
    hits = []
    for engine, work in resources.items():
        starts = sorted({releases[i] for i in work})
        stops = sorted({latest[i] for i in work})
        for first in starts:
            for last in stops:
                if last < first:
                    continue
                terms = {i: q for i, q in work.items() if releases[i] >= first and latest[i] <= last}
                charge = sum(terms.values())
                slots = (last - first + 1) * capacities[engine]
                if terms and charge >= slots:
                    hits.append((last - first, first, last, engine, charge, slots, terms))
    return sorted(hits, key=lambda row: row[:4])


def check_probe(arm, capacities, resources, tag, at_most, passes, starts, stops):
    """Replay earliest/latest propagation and detect an impossible clock ceiling."""
    releases, latest = starts, stops.copy()
    latest[tag] = min(latest[tag], at_most)
    steps = []
    for phase in range(passes + 1):
        releases, latest = close_paths(arm, releases, latest)
        for i, (lo, hi) in enumerate(zip(releases, latest, strict=True)):
            if lo > hi:
                return {"ceiling": at_most, "empty_clock": [arm.names[i], lo, hi], "propagation": steps}
        windows = mandatory_windows(resources, capacities, releases, latest)
        for _, first, last, engine, charge, slots, terms in windows:
            if charge > slots:
                return {
                    "ceiling": at_most,
                    "overload": {
                        "engine": engine,
                        "window": [first, last + 1],
                        "demand": charge,
                        "capacity": slots,
                        "issues": [(arm.names[i], q) for i, q in terms.items()],
                    },
                    "propagation": steps,
                }
        if phase == passes:
            return None
        changed = False
        for _, first, last, engine, _, slots, terms in windows:
            adjustments = []
            for i in resources[engine].keys() - terms.keys():
                lo, hi = releases[i], latest[i]
                if first <= lo <= last < hi:
                    releases[i] = last + 1
                    adjustments.append((arm.names[i], "release", lo, last + 1))
                elif lo < first <= hi <= last:
                    latest[i] = first - 1
                    adjustments.append((arm.names[i], "latest", hi, first - 1))
            if adjustments:
                changed = True
                steps.append(
                    {
                        "engine": engine,
                        "window": [first, last + 1],
                        "capacity": slots,
                        "issues": [(arm.names[i], q) for i, q in terms.items()],
                        "adjustments": sorted(adjustments),
                    }
                )
        if not changed:
            return None
    raise AssertionError("bounded propagation exceeded its pass limit")


def clock_window_bound(arm, capacities, *, issue, horizon, model_horizon=None, checks=4, passes=3):
    """Prove a clock lower bound conditional on this arm and finish <= horizon.

    Issue clocks lie in [0, model_horizon - 1]. By default the model horizon
    equals the finish cutoff.

    Each tested ceiling excludes every date at or below it if a signed lag,
    absolute release/deadline, or compulsory resource window contradicts it.
    Saturation can move endpoints, never split a domain. Return a bounded
    sequence of independently replayable exclusions; lack of proof leaves
    the current clock bound unchanged.
    """
    if model_horizon is None:
        model_horizon = horizon
    if (
        any(
            type(n) is not int or n < minimum
            for n, minimum in ((horizon, 1), (model_horizon, 1), (checks, 0), (passes, 0))
        )
        or model_horizon < horizon
    ):
        raise ValueError("invalid clock proof horizon or work limit")
    if issue not in arm.names:
        raise ValueError("tagged issue is absent")
    index = arm.names.index(issue)
    starts, stops = calendars(arm, horizon, model_horizon)
    releases, _ = close_paths(arm, starts, stops)
    initial = releases[index]
    lower = initial
    exclusions = []
    resources = engine_issues(arm, capacities)
    for test in range(initial, min(model_horizon, initial + checks)):
        proof = check_probe(arm, capacities, resources, index, test, passes, starts, stops)
        if proof is None:
            break
        exclusions.append(proof)
        lower = test + 1
    result = {
        "arm": arm.name,
        "issue": issue,
        "horizon": horizon,
        "initial_lower": initial,
        "lower": lower,
        "exclusions": exclusions,
    }
    if model_horizon != horizon:
        result["model_horizon"] = model_horizon
    return result
