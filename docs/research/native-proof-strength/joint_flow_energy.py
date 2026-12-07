"""Account for arithmetic overflow in a projected calendar with a fixed startup tally."""

from collections import Counter
from endpoint import WEIGHT, require
from prefix import CAPACITY, task_list


def energy_ledger(source, values, width, proof):
    horizon = proof["horizon"]
    require(0 < width <= horizon - 3, "startup and drain must be disjoint")
    tasks = task_list(source)
    charges = Counter()
    for engine, _, guard in tasks:
        if engine in WEIGHT and guard is not None:
            charges[guard] += WEIGHT[engine]
    calendars = {e: Counter() for e in WEIGHT}
    core = Counter()
    for engine, clock, guard in tasks:
        if engine not in WEIGHT or (guard is not None and values[max(guard, ~guard)] != int(guard >= 0)):
            continue
        tick = values[clock]
        require(0 <= tick < horizon, "arithmetic interval is outside the witness makespan")
        calendars[engine][tick] += 1
        if guard is None or charges[guard] == charges[~guard]:
            core[tick] += WEIGHT[engine]

    middle = range(width, horizon - 3)
    prefix_core = sum(core[tick] for tick in range(width))
    actual_drain = sum(core[tick] for tick in range(horizon - 3, horizon))
    require(sum(core.values()) == proof["core_lanes"], "witness compulsory workload differs from source proof")
    require(actual_drain <= proof["drain_credit_upper"], "witness exceeds the certified drain credit")
    middle_capacity = len(middle) * sum(CAPACITY[e] * WEIGHT[e] for e in WEIGHT)
    floor = max(0, proof["core_lanes"] - prefix_core - proof["drain_credit_upper"] - middle_capacity)
    report = {}
    weighted_excess = 0
    for engine, counts in calendars.items():
        capacity = CAPACITY[engine]
        early = sum(counts[tick] for tick in range(width))
        late = sum(counts[tick] for tick in range(horizon - 3, horizon))
        middle_excess = {tick: counts[tick] - capacity for tick in middle if counts[tick] > capacity}
        middle_unused = {tick: capacity - counts[tick] for tick in middle if counts[tick] < capacity}
        net = sum(counts.values()) - early - late - capacity * len(middle)
        require(sum(middle_excess.values()) - sum(middle_unused.values()) == net, "middle ledger does not balance")
        report[engine] = {
            "issues": sum(counts.values()),
            "startup": early,
            "drain": late,
            "middle_overloads": middle_excess,
            "middle_vacancies": middle_unused,
            "minimum_middle_excess_for_these_endpoint_counts": max(0, net),
        }
        weighted_excess += WEIGHT[engine] * sum(middle_excess.values())
    require(weighted_excess >= floor, "witness below the certified fixed-startup floor")
    return {
        "width": width,
        "middle_ticks": [width, horizon - 3],
        "actual_core_startup": prefix_core,
        "actual_core_drain": actual_drain,
        "universal_core_drain_upper": proof["drain_credit_upper"],
        "compulsory_lanes": proof["core_lanes"],
        "middle_weighted_capacity": middle_capacity,
        "minimum_weighted_excess_for_this_startup_tally": floor,
        "actual_middle_weighted_excess": weighted_excess,
        "engines": report,
    }
