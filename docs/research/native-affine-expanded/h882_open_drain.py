"""Certify the eight-VALU drain on the expanded source with mode choices free."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHT, WEIGHTED_CAPACITY, read_model, require
from expanded_setup_recovery import implication_sources, old_arms, source_edges, tail_path
from expanded_floor import SOURCE as SOURCE_SHA
from prefix import task_list
from scripts.research.cpsat_schedule_crossover import enabled, hint_values
from threshold_objective import makespan_index

TARGET = 882
BASE_SHA = "2b4c9b9a73d6ba115771751d44e0c0f1c16d76c69915f20b167beba4e9504e1a"
PRICING_SHA = "f93460bb9e9c2ccff3b0dff7eb3db251be5f3c4477f0b5487a2d9f063ef9efda"


def checked_receipt(raw, expected):
    require(sha256(raw).hexdigest() == expected, "predecessor certificate digest differs")
    data = json.loads(raw)
    require(data["source_sha256"] == SOURCE_SHA, "predecessor certificate source differs")
    return data


def tail_cover(edges, clock, goal, active, choices, needed):
    paths = []
    for arm in sorted(choices):
        path = tail_path(edges, clock, goal, active | {arm})
        if path is not None:
            paths.append({"arm": arm, "source_rows_and_lags": path})
        if len(paths) == needed:
            return paths
    raise ValueError(f"clock {clock} lacks {needed} checked four-tick paths")


def setup_release(source, edges, scalar, vector, active):
    scalar_release, scalar_row = max(
        (source.variables[before].domain[0] + lag, row)
        for before, lag, row, guards in edges[scalar]
        if guards <= active
    )
    vector_lag, vector_row = max(
        (lag, row) for before, lag, row, guards in edges[vector] if before == scalar and guards <= active
    )
    return {"minimum_release": scalar_release + vector_lag, "source_rows": [scalar_row, vector_row]}


def vector_workload(tasks):
    offset = 0
    coefficients = Counter()
    for engine, _, guard in tasks:
        if engine != "cumul_valu":
            continue
        if guard is None:
            offset += 1
        elif guard >= 0:
            coefficients[guard] += 1
        else:
            offset += 1
            coefficients[~guard] -= 1
    return offset, sorted((bit, value) for bit, value in coefficients.items() if value)


def prove(raw, base_raw, pricing_raw):
    require(sha256(raw).hexdigest() == SOURCE_SHA, "expanded source digest differs")
    base = checked_receipt(base_raw, BASE_SHA)
    pricing = checked_receipt(pricing_raw, PRICING_SHA)
    require(
        base["candidate_sha256"] == pricing["base_candidate_sha256"]
        and base["arithmetic_rhs"] == pricing["arithmetic_rhs"]
        and pricing["formula"] == "60*M - 8*sum(447 optional bits) >= 52850"
        and pricing["minimum_relative_tail"] >= 4
        and pricing["minimum_release"] >= 4
        and base["absolute_min_core_release"] >= 0
        and base["relative_min_core_tail"] >= 1,
        "expected checked pricing and middle-only placement",
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    names = {v.name: i for i, v in enumerate(source.variables) if v.name}
    goal = makespan_index(source)
    priced = set(pricing["all_guard_indices"])
    require(len(priced) == 447, "priced issue set differs")
    price_limit = (WEIGHTED_CAPACITY * TARGET - pricing["arithmetic_rhs"]) // WEIGHT["cumul_valu"]
    require(price_limit == 8, "expected at most eight priced issues at H882")
    arms = old_arms(source, priced)
    new_arms = set(arms.values())
    implication = implication_sources(source)
    edges = source_edges(source)

    old_names = ((2165, 2166), (2171, 2172))
    old_on = {names[f"alt_present_{op}"] for pair in old_names for op in pair}
    setup = names["alt_present_12028"]
    producer = names["alt_present_12027"]
    vector_guards = {names[f"alt_present_{vector}"] for _, vector in old_names} | {setup}
    tasks = task_list(source)
    charge = Counter()
    vector_events = Counter()
    for engine, clock, guard in tasks:
        if engine not in WEIGHT:
            continue
        charge[guard] += WEIGHT[engine]
        if engine == "cumul_valu":
            require(source.variables[clock].domain[0] >= 0, "potential VALU issue before tick zero")
            vector_events[guard, clock] += 1
    balanced = {g for g in charge if g is not None and g >= 0 and charge[g] == charge[~g]}
    require(charge[None] + sum(charge[g] for g in balanced) == base["core_mass"], "core charge differs")
    offset, terms = vector_workload(tasks)
    hint = hint_values(source)
    active_vectors = sum(
        count for (guard, _), count in vector_events.items() if guard is None or enabled([guard], hint)
    )
    require(offset + sum(coeff * hint[bit] for bit, coeff in terms) == active_vectors == 5273, "vector count differs")
    vector_counts = Counter()
    for (guard, _), count in vector_events.items():
        vector_counts[guard] += count
    require(all(vector_counts[g] == 1 for g in priced), "priced vector interval membership differs")
    non_core = {guard for guard, _ in vector_events if guard is not None and charge[guard] != charge[~guard]}
    require(
        non_core - priced == vector_guards and all(vector_counts[g] == 1 for g in vector_guards),
        "unpriced setup vector coverage differs",
    )

    old_proofs = []
    for scalar_op, vector_op in old_names:
        scalar = names[f"alt_present_{scalar_op}"]
        vector = names[f"alt_present_{vector_op}"]
        consumers = implication[vector] & arms.keys()
        clock = names[f"c{vector_op}"]
        require(
            len(consumers) == 62 and vector in implication[scalar] and vector_events[vector, clock] == 1,
            "old setup presence relation differs",
        )
        release = setup_release(source, edges, names[f"c{scalar_op}"], clock, old_on)
        require(release["minimum_release"] >= 3, "old setup vector released too early")
        old_proofs.append(
            {
                "clock": clock,
                "release": release,
                "consumers": len(consumers),
                "paths": tail_cover(edges, clock, goal, old_on, consumers, price_limit + 1),
            }
        )

    unowned = []
    for item in base["unowned"]:
        interval = source.constraints[item["interval"]]
        require(interval.HasField("interval") and not interval.enforcement_literal, "unexpected omitted interval")
        (clock,) = interval.interval.start.vars
        require(source.variables[clock].name == item["clock"], "omitted clock differs")
        unowned.append(
            {
                "clock": clock,
                "paths": tail_cover(edges, clock, goal, old_on, arms, price_limit + 1),
            }
        )
    require(len(unowned) == 2, "missing previously omitted intervals")

    new_clock = names["c12028"]
    require(vector_events[setup, new_clock] == 1 and setup in implication[producer], "new setup interval differs")
    exact_terms = {setup: 1} | {arm: -1 for arm in new_arms}
    implication_rows = []
    for i, row in enumerate(source.constraints):
        if not row.HasField("linear") or row.enforcement_literal:
            continue
        lin = row.linear
        if (
            len(lin.vars) == len(exact_terms)
            and list(lin.domain) == [-(1 << 63), 0]
            and dict(zip(lin.vars, lin.coeffs, strict=True)) == exact_terms
        ):
            implication_rows.append(i)
    require(len(implication_rows) == 1, "common setup does not require some new arm")
    new_on = old_on | {setup, producer}
    new_release = setup_release(source, edges, names["c12027"], new_clock, new_on)
    require(new_release["minimum_release"] >= 2, "common setup vector released too early")
    new_paths = tail_cover(edges, new_clock, goal, new_on, new_arms, len(new_arms))

    drain = base["owned_drain"]
    require(
        drain["initial_drain_candidate_intervals"] == drain["owned_drain_candidate_intervals"] == 864
        and drain["conditional_exclusions"] == []
        and drain["three_clock_arithmetic_upper"] == 64,
        "unexpected original owner-credit certificate",
    )
    return {
        "source_sha256": SOURCE_SHA,
        "base_certificate_sha256": BASE_SHA,
        "pricing_certificate_sha256": PRICING_SHA,
        "maximum_horizon": TARGET,
        "max_priced_modes": price_limit,
        "checked_core_arithmetic_charge": base["core_mass"],
        "vector_workload": {
            "offset": offset,
            "nonzero_guard_terms": len(terms),
            "coefficients_sha256": sha256(json.dumps(terms).encode()).hexdigest(),
            "incumbent_vector_count": active_vectors,
        },
        "priced_vector_intervals": {
            "count": len(priced),
            "minimum_release": pricing["minimum_release"],
            "minimum_tail": pricing["minimum_relative_tail"],
        },
        "old_setup_tails": old_proofs,
        "former_unowned_tails": unowned,
        "common_setup_use_row": implication_rows[0],
        "common_setup_release": new_release,
        "common_setup_new_arm_paths": len(new_paths),
        "common_setup_path_sha256": sha256(json.dumps(new_paths, sort_keys=True).encode()).hexdigest(),
        "common_setup_path_example": new_paths[0],
        "owned_core_drain_lane_upper": drain["three_clock_arithmetic_upper"],
        "drain_valu_upper": drain["three_clock_arithmetic_upper"] // WEIGHT["cumul_valu"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("pricing", type=Path)
    args = parser.parse_args()
    data = prove(read_model(args.source), args.base.read_bytes(), args.pricing.read_bytes())
    print(json.dumps(data, indent=2), flush=True)


if __name__ == "__main__":
    main()
