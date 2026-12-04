"""Channel interior order-statistic cuts for the native mandatory LOAD forks."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from cpsat_lab import compare_models
from endpoint import WEIGHTED_CAPACITY, close_bounds, objective_cap, read_model, require, tighten
from global_service import geometry
from load_group_energy import HERE, build as group_energy
from optimizer import MAX, MIN, linear, new_var
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment
from startup_compare import unique_variable
from startup_service import fixed_mode_network

HORIZON = 882
FORK_CERTIFICATE_SHA = "15da6bf84400c3c232bd5b276d03b3d4cf4188e5d2359049c9bb05424ab633bc"
GLOBAL_CERTIFICATE_SHA = "51cdfb825f7e919db4989ef9426611ea98cf3a0ba3eec2cab4ad78dff5b74bf7"
ENERGY_CERTIFICATE_SHA = "4a807eddee281f35bfd60e75524d29a44e23ae6a3636292f6f47cc77222a5c69"


def receipt(name, expected):
    data = (HERE / name).read_bytes()
    require(sha256(data).hexdigest() == expected, f"unexpected versioned receipt: {name}")
    return json.loads(data)


def window_limit(first, last, load_capacity, loads_per_fork):
    """Upper bound on forks with producer >= first and join <= last."""
    require(load_capacity > 0 and loads_per_fork > 0, "expected positive LOAD capacity and fork demand")
    return load_capacity * max(0, last - first - 2) // loads_per_fork


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def signed_hulls(model, horizon=None):
    proof = cp_model_pb2.CpModelProto()
    proof.CopyFrom(model)
    add_choice_lags(proof, {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]})
    if horizon is not None:
        objective_cap(proof, horizon)
    _, _, bounds, _, _, _ = tighten(proof)
    return bounds


def threshold_count(model, clocks, cutoff, name, hints):
    flags = []
    for clock in clocks:
        value = hints[clock] <= cutoff
        flag = new_var(model, f"{name}_clock_{clock}", 0, 1, value)
        linear(model, "load_rank_clock_at_or_before_cutoff", [(clock, 1)], MIN, cutoff, flag)
        linear(model, "load_rank_clock_after_cutoff", [(clock, 1)], cutoff + 1, MAX, ~flag)
        flags.append(flag)
    count = new_var(model, name, 0, len(flags), sum(hints[i] <= cutoff for i in clocks))
    linear(model, "load_rank_count_definition", [(count, 1), *((flag, -1) for flag in flags)], 0, 0)
    return count


def native_global_rows(raw, model):
    """Reproduce the exact archived two-row comparator without rerunning a solver."""
    proof = receipt("global-service-certificate.json", GLOBAL_CERTIFICATE_SHA)
    require(proof["source_sha256"] == sha256(raw).hexdigest(), "unexpected global comparator source")
    goal, shifts, optional, _, _ = geometry(raw)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    linear(
        source,
        "relative_global_arithmetic_service",
        [(goal, WEIGHTED_CAPACITY), *((b, -8) for b in sorted(optional))],
        proof["arithmetic_rhs"],
        MAX,
    )
    linear(
        source,
        "relative_global_vector_service",
        [(goal, 6), (shifts, 1), *((b, -1) for b in sorted(optional))],
        proof["vector_rhs"],
        MAX,
    )
    require(digest(source) == proof["candidate_sha256"], "did not reproduce native global comparator")
    model.constraints.extend(source.constraints[-2:])
    return goal


def endpoint_counterexample(model, forks, bands, a, b, upper):
    """Test independence from fork lags and all six extrema on endpoint clocks."""
    original = hint_values(model)

    def extrema(values, band):
        return min(values[i] for i in band["producers"]), max(values[i] for i in band["joins"])

    reference = [extrema(original, band) for band in bands]
    for fork in sorted(forks, key=lambda f: original[f["producer"]], reverse=True):
        p, q = fork["producer"], fork["join"]
        if not (original[p] < a and original[q] <= b and a + fork["lag"] <= b):
            continue
        candidate = original.copy()
        candidate[p], candidate[q] = a, max(original[q], a + fork["lag"])
        if [extrema(candidate, band) for band in bands] != reference:
            continue
        require(
            all(candidate[row["join"]] - candidate[row["producer"]] >= row["lag"] for row in forks),
            "endpoint counterexample violates a single-fork lag",
        )
        before = sum(candidate[row["producer"]] < a for row in forks)
        joined = sum(candidate[row["join"]] <= b for row in forks)
        if joined - before > upper:
            return {
                "producer": model.variables[p].name,
                "join": model.variables[q].name,
                "original_dates": [original[p], original[q]],
                "calendar_dates": [candidate[p], candidate[q]],
                "unchanged_band_extrema": reference,
                "producers_before": before,
                "joins_by": joined,
                "cdf_difference": joined - before,
            }
    raise ValueError("no endpoint-only counterexample to the extrema rows")


def signed_calendar_control(model, forks, bands, counterexample, a, b, goal, capacity):
    """Reproduce a violating calendar in the signed native timing relaxation."""
    shadow = cp_model_pb2.CpModelProto()
    shadow.CopyFrom(model)
    donor = hint_values(model)
    shift = unique_variable(model, "shift_878")
    total = unique_variable(model, "total_shifted_ops")
    require(donor[shift] == 0 and donor[total] == 904, "unexpected native timing donor")
    donor[shift], donor[total] = 1, 905
    verify_assignment(model, donor)
    objective_cap(shadow, HORIZON)
    booleans = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(shadow, booleans)
    bounds, edges = fixed_mode_network(shadow, booleans, donor)
    n = len(model.variables)

    def lower(i, v):
        bounds[i] = max(bounds[i], v)

    def upper(i, v):
        bounds[n + i] = max(bounds[n + i], -v)

    for i, v in ((goal, HORIZON), (total, donor[total])):
        lower(i, v)
        upper(i, v)
    for band in bands:
        p, q = band["producers"], band["joins"]
        first, last = min(p, key=donor.__getitem__), max(q, key=donor.__getitem__)
        for i in p:
            lower(i, donor[first])
        for i in q:
            upper(i, donor[last])
        upper(first, donor[first])
        lower(last, donor[last])
    moved = unique_variable(model, counterexample["producer"])
    for fork in forks:
        p, q = fork["producer"], fork["join"]
        if p != moved and donor[p] < a:
            upper(p, a - 1)
        else:
            lower(p, a)
        if donor[q] <= b:
            upper(q, b)
        else:
            lower(q, b + 1)

    closed = close_bounds(bounds, edges, {})
    point = closed[:n]
    signed = point + [-v for v in point]
    require(all(v >= lo for v, lo in zip(signed, closed, strict=True)), "signed calendar violated a native hull")
    require(
        all(signed[t] >= signed[i] + lag for t, parents in edges.items() for i, lag in parents),
        "signed calendar violated an active edge",
    )
    require(all(point[i] == donor[i] for i in booleans), "timing calendar changed a fixed mode")
    require(
        all(
            min(point[i] for i in g["producers"]) == min(donor[i] for i in g["producers"])
            and max(point[i] for i in g["joins"]) == max(donor[i] for i in g["joins"])
            for g in bands
        ),
        "timing calendar changed a prior extrema pair",
    )
    for row in model.constraints[-2:]:
        require(
            sum(k * point[i] for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True)) >= row.linear.domain[0],
            "timing calendar violated a global service row",
        )
    before = sum(point[r["producer"]] < a for r in forks)
    joined = sum(point[r["join"]] <= b for r in forks)
    require(
        (before, joined) == (counterexample["producers_before"], counterexample["joins_by"]),
        "timing calendar changed the endpoint counts",
    )
    in_window = [r for r in forks if point[r["producer"]] >= a and point[r["join"]] <= b]
    calendar = Counter(point[i] for r in in_window for i in r["loads"])
    require(all(a + 1 <= t <= b - 2 for t in calendar), "calendar lost a certified LOAD window")
    return {
        "makespan": point[goal],
        "shift_count": point[total],
        "checked_signed_edges": sum(map(len, edges.values())),
        "forks_in_window": len(in_window),
        "loads_in_window": sum(calendar.values()),
        "overload_from_selected_loads": sum(max(0, used - capacity) for used in calendar.values()),
        "point_sha256": sha256(json.dumps(point, separators=(",", ":")).encode()).hexdigest(),
    }


def build(raw):
    source = sha256(raw).hexdigest()
    _, model, bands = group_energy(raw)
    energy = receipt("load-group-energy-static.json", ENERGY_CERTIFICATE_SHA)
    require(
        energy["source_sha256"] == source and digest(model) == energy["candidate_sha256"] and bands == energy["bands"],
        "unexpected six-span comparator",
    )
    forks_receipt = receipt("fork-join-source.json", FORK_CERTIFICATE_SHA)
    require(forks_receipt["source_sha256"] == source, "fork receipt differs from source")
    forks = forks_receipt["rows"]
    p = [r["producer"] for r in forks]
    q = [r["join"] for r in forks]
    loads = [i for row in forks for i in row["loads"]]
    load_sizes = {len(row["loads"]) for row in forks}
    require(
        len(forks) == len(set(p)) == len(set(q)) == 64 and load_sizes == {8} and len(loads) == len(set(loads)),
        "unexpected shared LOAD fork incidence",
    )
    (resource,) = [c.cumulative for c in model.constraints if c.name == "cumul_load"]
    require(not resource.capacity.vars, "nonconstant LOAD capacity")
    capacity, per_fork = resource.capacity.offset, load_sizes.pop()
    goal = native_global_rows(raw, model)
    absolute = signed_hulls(model)
    capped = signed_hulls(model, HORIZON)
    n = len(model.variables)
    early_a = min(absolute[i] for i in p)
    late_b = max(-capped[n + i] for i in q)
    rank = len(forks) // 2
    earliest_mid_join = early_a + (rank * per_fork + capacity - 1) // capacity + 2
    latest_mid_producer = late_b - (rank * per_fork + capacity - 1) // capacity - 2

    hints = hint_values(model)
    mid_a = sorted(hints[i] for i in p)[rank - 2]
    mid_b = sorted(hints[i] for i in q)[rank - 1]
    mid_cap = window_limit(mid_a, mid_b, capacity, per_fork)
    require(
        1 < mid_cap < rank and sum(hints[i] <= mid_b for i in q) - sum(hints[i] < mid_a for i in p) == mid_cap,
        "reference ranks do not saturate the interior CDF row",
    )
    counterexample = endpoint_counterexample(model, forks, bands, mid_a, mid_b, mid_cap)
    timing_control = signed_calendar_control(model, forks, bands, counterexample, mid_a, mid_b, goal, capacity)
    early_q = threshold_count(model, q, earliest_mid_join - 1, "load_rank_early_joins", hints)
    late_p = threshold_count(model, p, latest_mid_producer, "load_rank_begun_by_late_median", hints)
    mid_p = threshold_count(model, p, mid_a - 1, "load_rank_mid_producers", hints)
    mid_q = threshold_count(model, q, mid_b, "load_rank_mid_joins", hints)
    balance = new_var(
        model,
        "load_rank_mid_cdf_difference",
        -len(forks),
        len(forks),
        sum(hints[i] <= mid_b for i in q) - sum(hints[i] < mid_a for i in p),
    )
    linear(model, "load_rank_mid_balance", [(balance, 1), (mid_q, -1), (mid_p, 1)], 0, 0)
    short = new_var(model, "load_rank_at_most_h882", 0, 1, hints[goal] <= HORIZON)
    linear(model, "load_rank_short_horizon", [(goal, 1)], MIN, HORIZON, short)
    linear(model, "load_rank_long_horizon", [(goal, 1)], HORIZON + 1, MAX, ~short)

    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(model)
    linear(candidate, "load_rank_first_32_joins_need_capacity", [(early_q, 1)], MIN, rank - 1)
    linear(candidate, "load_rank_last_32_producers_need_capacity", [(late_p, 1)], rank + 1, MAX, short)
    linear(candidate, "load_rank_interior_cdf_capacity", [(balance, 1)], MIN, mid_cap)
    verify_assignment(candidate, hint_values(candidate))
    return (
        model,
        candidate,
        {
            "source_sha256": source,
            "baseline_sha256": digest(model),
            "candidate_sha256": digest(candidate),
            "forks": len(forks),
            "distinct_loads": len(loads),
            "load_capacity": capacity,
            "loads_per_fork": per_fork,
            "unconditional_earliest_producer": early_a,
            "unconditional_lower_32nd_join": earliest_mid_join,
            "horizon_882_latest_join": late_b,
            "horizon_882_upper_33rd_producer": latest_mid_producer,
            "interior_window": [mid_a, mid_b],
            "interior_cdf_upper": mid_cap,
            "donor_joins_by_end": sum(hints[i] <= mid_b for i in q),
            "donor_producers_before_start": sum(hints[i] < mid_a for i in p),
            "endpoint_only_counterexample": counterexample,
            "signed_timing_control": timing_control,
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", action="store_true")
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    baseline, candidate, facts = build(read_model(args.source))
    args.output.mkdir()
    (args.output / "construction.json").write_text(json.dumps(facts, indent=2) + "\n")
    print(json.dumps(facts), flush=True)
    if args.root:
        project = [
            r"load_rank_(?:early_joins|begun_by_late_median|mid_producers|mid_joins|mid_cdf_difference)",
            r"load_rank_.*_clock_.*",
        ]
        for label, fix in (
            ("free", {}),
            ("middle_completion_count", {"load_rank_mid_joins": facts["donor_joins_by_end"]}),
        ):
            result = compare_models(
                baseline,
                candidate,
                stage="root",
                project=project,
                upper={"makespan": HORIZON},
                fix=fix,
                retain_domains=True,
                deterministic_budget=args.budget,
            )
            result.write_details(args.output / f"{label}.json.gz")
            print(json.dumps({label: result.report}), flush=True)


if __name__ == "__main__":
    main()
