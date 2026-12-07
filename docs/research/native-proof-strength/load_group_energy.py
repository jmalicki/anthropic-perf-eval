"""Expose combined time required by disjoint mandatory LOAD forks on source clocks."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
import math

from ortools.sat import cp_model_pb2

from cpsat_lab import compare_models, compare_proof_effort
from endpoint import close_bounds, objective_cap, read_model, require, tighten
from choice_lags import add_choice_lags
from prefix import task_list
from startup_service import active, fixed_mode_network
from startup_compare import unique_variable
from fork_join import HERE, build as single_forks, hint_values, verify_assignment
from global_service import build as build_global
from optimizer import MAX, linear


@dataclass(frozen=True)
class Fork:
    producer: int
    join: int
    loads: tuple[int, ...]


def choose_bands(forks, values, capacity):
    """Select donor-tight unions. Only their membership depends on the donor."""
    windows = [(values[f.producer] + 1, values[f.join] - 1) for f in forks]
    bands = set()
    for lo in sorted({a for a, _ in windows}):
        for hi in sorted({b for _, b in windows}):
            if lo >= hi:
                continue
            members = tuple(i for i, (start, stop) in enumerate(windows) if lo <= start and stop <= hi)
            if len(members) >= 2 and sum(len(forks[i].loads) for i in members) == capacity * (hi - lo):
                bands.add(members)
    return sorted(bands | {tuple(range(len(forks)))}, key=lambda g: (len(g), g))


def extremum(model, ids, sign, name, hint):
    select = min if sign == -1 else max
    domains = [model.variables[i].domain for i in ids]
    idx = len(model.variables)
    model.variables.add(name=name, domain=[select(d[0] for d in domains), select(d[-1] for d in domains)])
    maximum = model.constraints.add(name=name + "_definition").lin_max
    maximum.target.vars.append(idx)
    maximum.target.coeffs.append(sign)
    for i in ids:
        maximum.exprs.add(vars=[i], coeffs=[sign])
    model.solution_hint.vars.append(idx)
    model.solution_hint.values.append(select(hint[i] for i in ids))
    return idx


def build(raw):
    baseline, rows, _ = single_forks(raw)
    forks = [Fork(r["producer"], r["join"], tuple(r["loads"])) for r in rows]
    require(
        forks and len({load for f in forks for load in f.loads}) == sum(len(f.loads) for f in forks),
        "reused mandatory issue",
    )
    (resource,) = [c.cumulative for c in baseline.constraints if c.name == "cumul_load"]
    require(not resource.capacity.vars and resource.capacity.offset == 2, "LOAD capacity changed")
    capacity = resource.capacity.offset
    hint = hint_values(baseline)
    bands = choose_bands(forks, hint, capacity)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(baseline)
    metadata = []
    energy = []
    for group, members in enumerate(bands):
        producers = sorted({forks[i].producer for i in members})
        joins = sorted({forks[i].join for i in members})
        demand = sum(len(forks[i].loads) for i in members)
        lo = extremum(candidate, producers, -1, f"load_group_{group}_earliest_producer", hint)
        hi = extremum(candidate, joins, 1, f"load_group_{group}_latest_join", hint)
        # Every LOAD starts in [min(producers)+1, max(joins)-1).
        minimum = 2 + (demand + capacity - 1) // capacity
        energy.append((lo, hi, minimum))
        first = min(hint[p] for p in producers)
        last = max(hint[j] for j in joins)
        require(last - first >= minimum, "group energy excludes native donor")
        metadata.append(
            dict(producers=producers, joins=joins, load_count=demand, minimum_span=minimum, donor_span=[first, last])
        )
    for group, (lo, hi, minimum) in enumerate(energy):
        linear(candidate, f"load_group_{group}_energy", [(hi, 1), (lo, -1)], minimum, MAX)
    verify_assignment(candidate, hint_values(candidate))
    return baseline, candidate, metadata


def free_clock_windows(baseline, bands):
    """Combine unconditional source clock hulls with each certified span."""
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(baseline)
    add_choice_lags(model, {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]})
    objective_cap(model, 882)
    _, _, bounds, _, _, _ = tighten(model)
    n = len(model.variables)
    results = []
    for band in bands:
        producers, joins = band["producers"], band["joins"]
        minimum = band["minimum_span"]
        lower_p = min(bounds[i] for i in producers)
        upper_p = min(-bounds[n + i] for i in producers)
        lower_q = max(bounds[i] for i in joins)
        upper_q = max(-bounds[n + i] for i in joins)
        results.append(
            dict(
                load_count=band["load_count"],
                before=[[lower_p, upper_p], [lower_q, upper_q]],
                after=[[lower_p, min(upper_p, upper_q - minimum)], [max(lower_q, lower_p + minimum), upper_q]],
            )
        )
    return results


def clock_potential(bounds, edges):
    closed = close_bounds(bounds, edges, {})
    point = closed[: len(closed) // 2]
    signed = point + [-v for v in point]
    require(all(v >= lo for v, lo in zip(signed, closed, strict=True)), "control violated clock bound")
    require(
        all(signed[t] >= signed[o] + lag for t, parents in edges.items() for o, lag in parents),
        "control violated a source precedence",
    )
    return point


def point_digest(point):
    return sha256(json.dumps(point, separators=(",", ":")).encode()).hexdigest()


def clock_controls(baseline, bands):
    """Check a separating window and a compatible original LOAD calendar on the same modes."""
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(baseline)
    n = len(model.variables)
    donor = hint_values(model)
    shift = unique_variable(model, "shift_878")
    total = unique_variable(model, "total_shifted_ops")
    goal = unique_variable(model, "makespan")
    require(donor[shift] == 0 and donor[total] == 904, "unexpected 883 donor")
    donor[shift] = 1
    donor[total] = 905
    verify_assignment(model, donor)
    booleans = {i for i, var in enumerate(model.variables) if list(var.domain) == [0, 1]}
    add_choice_lags(model, booleans)
    objective_cap(model, 882)
    bounds, edges = fixed_mode_network(model, booleans, donor)
    bounds[total], bounds[n + total] = donor[total], -donor[total]
    bounds[goal], bounds[n + goal] = 882, -882
    band = next(r for r in bands if r["load_count"] == 32)
    first, last = band["donor_span"]
    short = bounds.copy()
    for i in band["producers"]:
        short[i] = max(short[i], first)
    for i in band["joins"]:
        short[n + i] = max(short[n + i], -(last - 1))
    point = clock_potential(short, edges)
    earliest = min(point[i] for i in band["producers"])
    latest = max(point[i] for i in band["joins"])
    require(latest - earliest < band["minimum_span"], "expected a strict separation")

    all_forks = max(bands, key=lambda r: r["load_count"])
    loads = [clock for engine, clock, guard in task_list(model) if engine == "cumul_load" and active(guard, donor)]
    held = set(loads) | set(all_forks["producers"]) | set(all_forks["joins"])
    for i in held:
        bounds[i] = max(bounds[i], donor[i])
        bounds[n + i] = max(bounds[n + i], -donor[i])
    other = clock_potential(bounds, edges)
    require(all(other[i] == donor[i] for i in held | booleans), "LOAD calendar changed")
    peak = max(Counter(other[i] for i in loads).values())
    require(peak <= 2 and other[goal] == 882, "incompatible LOAD calendar")
    for group in bands:
        span = max(other[i] for i in group["joins"]) - min(other[i] for i in group["producers"])
        require(span >= group["minimum_span"], "retained LOAD calendar violates a group span")

    return dict(
        coordinates=n,
        binary_choices=len(booleans),
        makespan=point[goal],
        total_shifts=point[total],
        source_edges=sum(map(len, edges.values())),
        min_producer=earliest,
        max_join=latest,
        span=latest - earliest,
        required_span=band["minimum_span"],
        point_sha256=point_digest(point),
        retained_load_calendar=dict(
            held_original_clocks=len(held),
            active_loads=len(loads),
            peak=peak,
            makespan=other[goal],
            point_sha256=point_digest(other),
        ),
    )


def compare(raw, baseline, candidate, bands, budget, *, relative_only=False):
    # Reproduce the all-horizon two-row lower bound before either comparison.
    priced, proof = build_global(raw, 2)
    cert = json.loads((HERE / "global-service-certificate.json").read_text())
    require(proof["candidate_sha256"] == cert["candidate_sha256"], "global basis differs")
    extrema_control = cp_model_pb2.CpModelProto()
    extrema_control.CopyFrom(candidate)
    require(
        all(row.name == f"load_group_{i}_energy" for i, row in enumerate(extrema_control.constraints[-len(bands) :])),
        "energy suffix changed",
    )
    del extrema_control.constraints[-len(bands) :]
    for model in (baseline, extrema_control, candidate):
        model.constraints.extend(priced.constraints[-2:])
    four = next(r for r in bands if r["load_count"] == 32)
    names = [v.name for v in extrema_control.variables[len(baseline.variables) :]]
    originals = [baseline.variables[i].name for i in four["producers"] + four["joins"]]
    probes = ("short_relative_span",) if relative_only else ("free_h882", "short_busy_window", "short_relative_span")
    for probe in probes:
        left, right = cp_model_pb2.CpModelProto(), cp_model_pb2.CpModelProto()
        left.CopyFrom(extrema_control)
        right.CopyFrom(candidate)
        upper = {"makespan": 882}
        if probe == "short_busy_window":
            first, last = four["donor_span"]
            for model in (left, right):
                for i in four["producers"]:
                    linear(model, f"probe_producer_lower_{i}", [(i, 1)], first, MAX)
            upper.update({baseline.variables[i].name: last - 1 for i in four["joins"]})
        if probe == "short_relative_span":
            group = bands.index(four)
            lo = unique_variable(candidate, f"load_group_{group}_earliest_producer")
            hi = unique_variable(candidate, f"load_group_{group}_latest_join")
            for model in (left, right):
                linear(model, "probe_group_span", [(hi, 1), (lo, -1)], -(1 << 63), four["minimum_span"] - 1)
        report = compare_models(
            left,
            right,
            stage="root",
            project=names + originals,
            upper=upper,
            retain_domains=True,
            deterministic_budget=2,
        ).report
        print(json.dumps({"probe": probe, "result": report}), flush=True)
    if relative_only:
        return
    print(
        json.dumps(
            {
                "probe": "full_objective",
                "result": compare_proof_effort(baseline, candidate, deterministic_budget=budget),
            }
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", action="store_true")
    parser.add_argument("--relative-only", action="store_true", help="run only the matched relative-span probe")
    parser.add_argument("--check", action="store_true", help="replay and compare the archived static receipt")
    parser.add_argument("--budget", type=float, default=8)
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be finite and positive")
    raw = read_model(HERE / "native-control.pb.gz")
    baseline, candidate, bands = build(raw)

    def digest(model):
        return sha256(model.SerializeToString(deterministic=True)).hexdigest()

    receipt = dict(
        source_sha256=sha256(raw).hexdigest(),
        baseline_sha256=digest(baseline),
        candidate_sha256=digest(candidate),
        bands=bands,
        control=clock_controls(baseline, bands),
        free_clock_windows=free_clock_windows(baseline, bands),
    )
    if args.check:
        require(receipt == json.loads((HERE / "load-group-energy-static.json").read_bytes()), "static receipt differs")
    print(json.dumps(receipt), flush=True)
    if args.compare or args.relative_only:
        compare(raw, baseline, candidate, bands, args.budget, relative_only=args.relative_only)


if __name__ == "__main__":
    main()
