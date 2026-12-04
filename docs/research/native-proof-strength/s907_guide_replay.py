"""Replay capacity-feasible S907 issue dates and their nearest signed calendars."""

from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import heapq
import json

from unconditioned_startup_service import (
    CAPACITY,
    H,
    HERE,
    NATIVE_SOURCE_SHA,
    WIDTH,
    active,
    add_choice_lags,
    arithmetic_core,
    close_bounds,
    cp_model_pb2,
    enabled,
    endpoint_network,
    objective_cap,
    read_model,
    require,
    task_list,
)

POINT_SHA = "b73372b7aa82a7a878039fc6a61f0ec3f4d2adc55dd74c49f48a0ba492b1228e"
DATES_SHA = "10e77f109deae3aa167d7e8feb637c826fb205d8b6df2413c3fc5075dfb150c8"


def read_archive(name, digest):
    raw = gzip.decompress((HERE / name).read_bytes())
    require(sha256(raw).hexdigest() == digest, f"digest mismatch for {name}")
    return json.loads(raw)


# The active-edge projection is shared with the native boundary transfer study (#585).
def active_edges(n, bounds, signed, jobs):
    # The nonnegative slack of a precedence edge is the shortest-path cost.
    # Traversal stops at the first active issue, so intermediate clocks are
    # projected out while every distinct active source/target keeps its greatest lag.
    outgoing = defaultdict(dict)
    for q, terms in signed.items():
        if q >= n:
            continue
        for p, lag in terms:
            slack = bounds[q] - bounds[p] - lag
            require(slack >= 0, "negative path cost")
            outgoing[p][q] = min(slack, outgoing[p].get(q, slack))
    for p in jobs:
        frontier = [(0, p)]
        lowest = {p: 0}
        while frontier:
            cost, q = heapq.heappop(frontier)
            if cost != lowest[q]:
                continue
            if q in jobs and q != p:
                yield p, q, bounds[q] - bounds[p] - cost
                continue
            for v, slack in outgoing.get(q, {}).items():
                new = cost + slack
                if v not in lowest or new < lowest[v]:
                    lowest[v] = new
                    heapq.heappush(frontier, (new, v))


def raw_rows(source, modes, jobs):
    for row in source.constraints:
        if not row.HasField("linear") or not enabled(row.enforcement_literal, modes):
            continue
        data = row.linear
        if len(data.vars) != 2 or sorted(data.coeffs) != [-1, 1] or len(data.domain) != 2:
            continue
        left = data.vars[list(data.coeffs).index(-1)]
        right = data.vars[list(data.coeffs).index(1)]
        if left in jobs and right in jobs:
            low, high = data.domain
            yield left, right, low, high


def lag_stats(edges, dates, jobs):
    categories = Counter()
    deficits = []
    for left, right, low, high in edges:
        diff = dates[right] - dates[left]
        if diff < low:
            deficits.append(low - diff)
        elif high is not None and diff > high:
            deficits.append(diff - high)
            left, right = right, left
        else:
            continue
        categories[f"{jobs[left]}_to_{jobs[right]}"] += 1
    return {
        "violations": len(deficits),
        "lag_shortfall": sum(deficits),
        "squared_lag_shortfall": sum(x * x for x in deficits),
        "maximum_lag_shortfall": max(deficits, default=0),
        "violations_by_engine_pair": dict(sorted(categories.items())),
    }


def capacity_stats(dates, jobs):
    occupancy = Counter((jobs[clock], tick) for clock, tick in dates.items())
    result = {}
    for engine, capacity in CAPACITY.items():
        peak = max((load for (resource, _), load in occupancy.items() if resource == engine), default=0)
        excess = [
            load - capacity for (resource, _), load in occupancy.items() if resource == engine and load > capacity
        ]
        result[engine] = {
            "capacity": capacity,
            "peak": peak,
            "overloaded_ticks": len(excess),
            "excess_slots": sum(excess),
            "max_excess": max(excess, default=0),
        }
    return result


def radius_calendar(dates, bounds, signed):
    n = len(bounds) // 2

    def project(radius):
        candidate = bounds.copy()
        for clock, date in dates.items():
            candidate[clock] = max(candidate[clock], date - radius)
            candidate[n + clock] = max(candidate[n + clock], -date - radius)
        try:
            return close_bounds(candidate, signed, {})
        except ValueError as error:
            if not str(error).startswith("empty variable hull during closure"):
                raise
            return None

    hi = 3
    coordinates = project(hi)
    require(coordinates is not None and project(hi - 1) is None, "archived radius is not minimal")
    require(
        all(coordinates[target] >= coordinates[p] + lag for target, terms in signed.items() for p, lag in terms),
        "signed replay failed",
    )
    result = {clock: coordinates[clock] for clock in dates}
    require(max(abs(result[i] - dates[i]) for i in dates) == hi, "wrong maximum displacement")
    return hi, result


def replay():
    raw = read_model(HERE / "native-control.pb.gz")
    require(sha256(raw).hexdigest() == NATIVE_SOURCE_SHA, "wrong native source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    point = read_archive("unconditioned-startup-point.json.gz", POINT_SHA)
    modes = point["original_values"]
    binary = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    require(len(modes) == len(source.variables) == point["original_variable_count"], "wrong source variable count")
    require(
        binary == set(point["binary_source_ids"]) and all(type(modes[i]) is int and modes[i] in (0, 1) for i in binary),
        "wrong source choices",
    )
    for row in source.constraints:
        if not enabled(row.enforcement_literal, modes):
            continue
        if row.HasField("linear") and set(row.linear.vars) <= binary:
            value = sum(coeff * modes[i] for i, coeff in zip(row.linear.vars, row.linear.coeffs, strict=True))
            domain = row.linear.domain
            require(
                any(lo <= value <= hi for lo, hi in zip(domain[::2], domain[1::2], strict=True)),
                "source choice row failed",
            )
        if row.HasField("bool_or"):
            require(any(enabled([literal], modes) for literal in row.bool_or.literals), "source Boolean clause failed")
    add_choice_lags(model, binary)
    objective_cap(model, H)
    tasks = task_list(model)
    active_tasks = [(clock, engine) for engine, clock, guard in tasks if active(guard, modes)]
    jobs = dict(active_tasks)
    require(
        len(jobs) == len(active_tasks) and jobs.keys() == set(point["active_issue_clock_ids"]),
        "wrong active source issue identities",
    )
    index = {var.name: i for i, var in enumerate(source.variables)}
    require(modes[index["makespan"]] == H and modes[index["total_shifted_ops"]] == 907, "wrong horizon or shift count")
    originals = {clock: modes[clock] for clock in jobs}
    bounds, signed = endpoint_network(model, tasks, modes, originals)
    n = len(model.variables)
    compressed = [(a, b, lag, None) for a, b, lag in active_edges(n, bounds, signed, jobs)]
    direct = list(raw_rows(source, modes, jobs))
    archive = read_archive("s907-guide-dates.json.gz", DATES_SHA)
    require(archive.keys() == {"initial", "repaired"}, "wrong guide identities")
    results = {}
    for name, coordinates in archive.items():
        dates = {int(clock): date for clock, date in coordinates.items()}
        require(dates.keys() == jobs.keys(), "wrong guide issue identities")
        require(
            all(type(date) is int and bounds[i] <= date <= -bounds[n + i] for i, date in dates.items()),
            "guide leaves an individual source window",
        )
        require(
            all(
                (WIDTH <= originals[i] < H - 3 and WIDTH <= date < H - 3) or date == originals[i]
                for i, date in dates.items()
            ),
            "guide changes an endpoint clock",
        )
        capacity = capacity_stats(dates, jobs)
        require(not any(row["excess_slots"] for row in capacity.values()), "guide overload")
        radius, nearest = radius_calendar(dates, bounds, signed)
        nearest_raw = lag_stats(direct, nearest, jobs)
        nearest_compressed = lag_stats(compressed, nearest, jobs)
        require(
            not nearest_raw["violations"] and not nearest_compressed["violations"],
            "nearest comparator violates a source difference row",
        )
        results[name] = {
            "capacity": capacity,
            "direct_source_rows": lag_stats(direct, dates, jobs),
            "compressed_spans": lag_stats(compressed, dates, jobs),
            "earliest_signed_comparator": {
                "minimum_radius": radius,
                "capacity": capacity_stats(nearest, jobs),
            },
        }
    return {
        "source_sha256": NATIVE_SOURCE_SHA,
        "point_sha256": POINT_SHA,
        "dates_sha256": DATES_SHA,
        "horizon": H,
        "shifts": 907,
        "active_clocks": len(jobs),
        "fixed_endpoint_clocks": sum(not WIDTH <= date < H - 3 for date in originals.values()),
        "raw_difference_rows": len(direct),
        "compressed_edges": len(compressed),
        "changed_dates": sum(date != archive["repaired"][clock] for clock, date in archive["initial"].items()),
        "startup_core_lanes": sum(
            8 if engine == "cumul_valu" else 1
            for engine, clock in arithmetic_core(tasks, modes)
            if originals[clock] < WIDTH
        ),
        "guides": results,
    }


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2, sort_keys=True))
