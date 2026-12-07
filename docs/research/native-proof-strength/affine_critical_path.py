"""Certify an all-horizon native chain and its aggregate service projection."""

import argparse
from hashlib import sha256
from itertools import combinations, product
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHTED_CAPACITY, read_model, require
from global_service import geometry
from joint_flow import hint_values, replay
from one_tick_retiming import strongest_path, unconditional_arcs
from optimizer import MAX, linear
from prefix import CAPACITY, task_list

HERE = Path(__file__).resolve().parent
SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
GLOBAL = "402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6"
WINDOWS = (
    ("c11002", "completion_c11098", ("shift_11096", "shift_11097")),
    ("c11674", "completion_c11770", ("shift_11768", "shift_11769")),
    ("c11898", "completion_c11994", ("shift_11930", "shift_11993")),
)


def path_lag(model, rows, start, end, guard):
    clock, lag = start, 0
    require(bool(rows), "missing source path")
    for index in rows:
        constraint = model.constraints[index]
        row = constraint.linear
        require(
            constraint.HasField("linear")
            and (not constraint.enforcement_literal or list(constraint.enforcement_literal) == [guard])
            and len(row.vars) == 2
            and set(row.coeffs) == {-1, 1},
            "expected an unconditional or bundle-guarded difference",
        )
        plus, minus = row.vars if row.coeffs[0] == 1 else row.vars[::-1]
        if clock == minus:
            clock, gain = plus, row.domain[0]
        else:
            require(clock == plus, "disconnected source path")
            clock, gain = minus, -row.domain[-1]
        require(gain >= 0, "expected a nonnegative bundle path leg")
        lag += gain
    require(clock == end, "source path ended at a different clock")
    return lag


def check_windows(model, name, certificate, graph):
    tasks = task_list(model)
    (resource,) = [r.cumulative for r in model.constraints if r.name == "cumul_alu"]
    membership = set(resource.intervals)
    windows, proof = [], []
    for expected, window in zip(WINDOWS, certificate["windows"], strict=True):
        before, after, names = expected
        first, last = name[before], name[after]
        require((window["before"], window["after"]) == (first, last), "unexpected window coordinates")
        require(window["capacity"] == CAPACITY["cumul_alu"], "unexpected window capacity")
        guards = tuple(name[g] for g in names)
        require(tuple(g for g, _ in window["groups"]) == guards, "unexpected bundle guards")
        intervals = set()
        for guard, lanes in window["groups"]:
            require(
                list(model.variables[guard].domain) == [0, 1] and len(lanes) == 8,
                "expected eight Boolean-controlled lanes",
            )
            for lane in lanes:
                interval = lane["interval"]
                require(interval in membership and interval not in intervals, "unverified or repeated lane interval")
                intervals.add(interval)
                row = model.constraints[interval]
                clock = row.interval.start.vars[0]
                require(
                    list(row.enforcement_literal) == [guard] and tasks.count(("cumul_alu", clock, guard)) == 1,
                    "lane is not the original unit ALU issue for this guard",
                )
                require(
                    path_lag(model, lane["release_rows"], first, clock, guard) >= 1
                    and path_lag(model, lane["deadline_rows"], clock, last, guard) >= 1,
                    "source does not put the lane inside the required window",
                )
        baseline_path = strongest_path(first, last, graph)
        require(sum(edge[2] for edge in baseline_path) == 2, "unexpected raw window span")
        require(len(intervals) > resource.capacity.offset, "two bundles fit in one tick")
        windows.append((first, last, guards))
        proof.append({"before": before, "after": after, "guards": names, "raw_path": baseline_path})
    return windows, proof


def service_terms(raw, model, receipt):
    require(receipt["source_sha256"] == SOURCE, "global service receipt names a different source")
    goal, shifts, optional, _, _ = geometry(raw)
    baseline = cp_model_pb2.CpModelProto()
    baseline.CopyFrom(model)
    linear(
        baseline,
        "relative_global_arithmetic_service",
        [(goal, WEIGHTED_CAPACITY), *((guard, -8) for guard in sorted(optional))],
        receipt["arithmetic_rhs"],
        MAX,
    )
    linear(
        baseline,
        "relative_global_vector_service",
        [(goal, 6), (shifts, 1), *((guard, -1) for guard in sorted(optional))],
        receipt["vector_rhs"],
        MAX,
    )
    require(
        sha256(baseline.SerializeToString(deterministic=True)).hexdigest() == receipt["candidate_sha256"] == GLOBAL,
        "global row assembly differs from the certified baseline",
    )
    return goal, shifts, sorted(optional), receipt["vector_rhs"]


def verify_projection(floor, pair_count, vector_rhs, horizon):
    """Independently enumerate the selected modes in the projected implications."""
    worst = {}
    for slack in range(pair_count + 1):
        permitted = []
        for bits in product((0, 1), repeat=2 * pair_count):
            doubles = sum(a * b for a, b in zip(bits[::2], bits[1::2], strict=True))
            active = sum(bits)
            # Check that the original-coordinate family captures the exact
            # double count without auxiliary Booleans.
            literals = tuple(zip(bits[::2], bits[1::2], strict=True))
            strongest = max(
                floor - len(subset) + sum(a + b for a, b in subset)
                for size in range(pair_count + 1)
                for subset in combinations(literals, size)
            )
            require(strongest == floor + doubles, "affine expansion differs from the exact double count")
            if doubles <= slack:
                permitted.append(active)
        maximum = max(permitted)
        require(maximum == pair_count + slack, "unexpected shift cardinality in the permitted mode patterns")
        worst[horizon - floor - slack] = {
            "maximum_doubles": slack,
            "maximum_selected_guards": maximum,
            "minimum_outside_shifts_minus_optional_vectors": vector_rhs - 6 * horizon - maximum,
        }
    return worst


def build(raw, certificate, service):
    require(sha256(raw).hexdigest() == certificate["source_sha256"] == SOURCE, "different original source")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    donor = hint_values(model)
    require(not replay(model, donor)["violations"], "the original hint failed full replay")
    by_name = {v.name: i for i, v in enumerate(model.variables)}
    graph = unconditional_arcs(model, donor)
    windows, window_proof = check_windows(model, by_name, certificate, graph)
    first, flow_release, _ = windows[0]
    flow_deadline, _, _ = windows[1]
    goal, shifts, optional, vector_rhs = service_terms(raw, model, service)
    require(by_name["makespan"] == goal, "different makespan clock")
    (shift_definition,) = [r for r in model.constraints if r.name == "total_shifted_ops_definition"]
    guards = [g for _, _, pair in windows for g in pair]
    source_shift_terms = dict(zip(shift_definition.linear.vars, shift_definition.linear.coeffs, strict=True))
    require(
        len(set(guards)) == len(guards) and all(source_shift_terms[g] == 1 for g in guards), "invalid shift partition"
    )

    flow_clocks = [by_name[clock] for clock in ("c11633", "c11638")]
    tasks = task_list(model)
    require(all(tasks.count(("cumul_flow", i, None)) == 1 for i in flow_clocks), "expected two mandatory FLOW issues")
    releases = [strongest_path(flow_release, i, graph) for i in flow_clocks]
    deadlines = [strongest_path(i, flow_deadline, graph) for i in flow_clocks]
    release = min(sum(edge[2] for edge in path) for path in releases)
    deadline = min(sum(edge[2] for edge in path) for path in deadlines)
    require(CAPACITY["cumul_flow"] == 1, "expected a one-slot FLOW resource")
    flow_lag = release + 1 + deadline
    rest = [strongest_path(windows[1][1], windows[2][0], graph), strongest_path(windows[2][1], goal, graph)]
    floor = 2 * len(windows) + flow_lag + sum(edge[2] for path in rest for edge in path)
    raw_flow_path = strongest_path(flow_release, flow_deadline, graph)
    raw_floor = sum(edge[2] for edge in strongest_path(first, goal, graph))
    require(flow_lag == sum(edge[2] for edge in raw_flow_path) + 1 and floor == raw_floor + 1, "unexpected FLOW lift")
    # One double survives the endpoint-only FLOW bound and the raw
    # connector with pair bonuses when those bounds are applied separately.
    horizon = 882
    start = horizon - floor
    doubles = 1
    require(max(floor, raw_floor + doubles) == horizon - start < floor + doubles, "projected control changed")

    linear(model, "affine_chain_flow_connector", [(flow_deadline, 1), (flow_release, -1)], flow_lag, MAX)
    for count in range(1, len(windows) + 1):
        for subset in combinations(range(len(windows)), count):
            terms = [(goal, 1), (first, -1), *((guard, -1) for i in subset for guard in windows[i][2])]
            suffix = "_".join(map(str, subset))
            linear(model, f"affine_chain_double_subset_{suffix}", terms, floor - count, MAX)
    service_rhs = vector_rhs + floor - len(windows)
    terms = [(goal, 7), (first, -1), (shifts, 1), *((g, -1) for g in [*guards, *optional])]
    linear(model, "affine_chain_outside_shift_service", terms, service_rhs, MAX)
    require(not replay(model, donor)["violations"], "new rows rejected the original incumbent")
    report = {
        "source_sha256": SOURCE,
        "candidate_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        "pair_windows": window_proof,
        "flow_release_paths": releases,
        "flow_deadline_paths": deadlines,
        "flow_connector_lag": flow_lag,
        "remaining_connector_paths": rest,
        "raw_makespan_lag": raw_floor,
        "chain_makespan_lag_before_double_bonuses": floor,
        "outside_shift_service_rhs": service_rhs,
        "h882_projection_by_c11002": verify_projection(floor, len(windows), vector_rhs, horizon),
        "projected_control": {
            "makespan": horizon,
            "c11002": start,
            "selected_pair_guards": 2,
            "doubles": doubles,
            "outside_shifts_minus_optional_vectors": vector_rhs - 6 * horizon - 2,
            "separate_lower_lag": max(floor, raw_floor + doubles),
            "joint_lower_lag": floor + doubles,
        },
        "added_rows": 2 ** len(windows) + 1,
        "added_variables": 0,
    }
    return model, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="write the uncapped native objective with the derived rows")
    args = parser.parse_args()
    source = read_model(HERE / "native-control.pb.gz")
    certificate = json.loads((HERE / "affine-critical-path-certificate.json").read_bytes())
    service = json.loads((HERE / "global-service-certificate.json").read_bytes())
    candidate, report = build(source, certificate, service)
    if args.export:
        with args.export.open("xb") as output:
            output.write(candidate.SerializeToString(deterministic=True))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
