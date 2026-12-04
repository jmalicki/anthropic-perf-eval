"""Check a two-packet scalar fork/join lag on the reduced native compiler export."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path

from ortools import __version__ as ortools_version
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import objective_cap, read_model, require
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear
from prefix import CAPACITY, task_list
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop

HERE = Path(__file__).parent
SOURCE = HERE.parent / "cpsat-lab-lane-channel" / "sorted-3r-b16.pb.gz"
SOURCE_SHA = "9abff32046208256baa6e3c4394142bc2e0e5746b2ee6a7ed84c0495b31457a5"
FORK = "c165"
JOIN = "completion_c169"
OPERATIONS = (167, 168)
HORIZON = 53
WALL_BACKSTOP = 120


def difference_arcs(model, guard=None):
    """Read nonnegative lags from source rows active unconditionally or on one arm."""
    arcs = defaultdict(list)
    for index, row in enumerate(model.constraints):
        if row.enforcement_literal and list(row.enforcement_literal) != [guard]:
            continue
        if not row.HasField("linear"):
            continue
        expr = row.linear
        if len(expr.vars) != 2 or set(expr.coeffs) != {-1, 1}:
            continue
        before = expr.vars[list(expr.coeffs).index(-1)]
        after = expr.vars[list(expr.coeffs).index(1)]
        for start, end, lag in ((before, after, expr.domain[0]), (after, before, -expr.domain[-1])):
            if lag >= 0:
                arcs[start].append((end, lag, index))
    return arcs


def reach(arcs, origin, steps):
    """Return strongest paths with bounded row count and stable shortest ties."""
    labels = {origin: (0, ())}
    for _ in range(steps):
        updated = labels.copy()
        for start, (distance, rows) in labels.items():
            for end, lag, index in arcs.get(start, ()):
                candidate = (distance + lag, (*rows, index))
                if end not in updated or candidate[0] > updated[end][0]:
                    updated[end] = candidate
        labels = updated
    return labels


def append_cut(model):
    names = {var.name: i for i, var in enumerate(model.variables)}
    fork, join = names[FORK], names[JOIN]
    shifts = [names[f"shift_{op}"] for op in OPERATIONS]
    tasks = task_list(model)
    require(CAPACITY["cumul_alu"] == 12, "unexpected ALU capacity")
    unguarded = difference_arcs(model)
    releases = reach(unguarded, fork, 3)
    common, path = reach(unguarded, fork, 5)[join]
    require(common >= 1, "missing lower bound with both shifts off")
    evidence = {"fork": fork, "join": join, "always_valid_path": path, "always_valid_lag": common, "packets": []}
    distinct = set()
    for op, guard in zip(OPERATIONS, shifts, strict=True):
        require(list(model.variables[guard].domain) == [0, 1], "shift is not Boolean")
        lanes = [names[f"alu_c{op}_{i}"] for i in range(8)]
        guarded = difference_arcs(model, guard)
        rows = []
        for lane in lanes:
            require(lane not in distinct and tasks.count(("cumul_alu", lane, guard)) == 1, "missing native ALU lane")
            distinct.add(lane)
            release, release_path = releases[lane]
            arrival, join_path = reach(guarded, lane, 3)[join]
            require(release >= 1 and arrival >= 1, "lane lacks the shared one-clock release and deadline")
            rows.append({"lane": lane, "release_path": release_path, "join_path": join_path})
        evidence["packets"].append({"op": op, "mode": guard, "lanes": rows})
    require(len(distinct) == 16, "expected two disjoint packets with 16 lanes")

    # If either packet is present, at least one tick lies between the anchors.
    # If both are present, sixteen unit issues require at least two ticks at capacity twelve.
    result = cp_model_pb2.CpModelProto()
    result.CopyFrom(model)
    linear(result, "conditional_scalar_fork_join", [(join, 1), (fork, -1), *((g, -1) for g in shifts)], 1, MAX)
    values = hint_values(model)
    require(not replay(model, values)["violations"] and not replay(result, values)["violations"], "invalid incumbent")
    return result, (fork, join, shifts), evidence


def probe(source, symbols, arm, query, budget):
    fork, join, shifts = symbols
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    if not query.startswith("unrestricted_"):
        objective_cap(model, HORIZON)
    model.ClearField("objective")
    model.ClearField("solution_hint")
    for guard in shifts:
        linear(model, "both_scalar_packets", [(guard, 1)], 1, 1)
    challenge = query != "feasible_control"
    if challenge:
        linear(model, "lag_at_most_two", [(join, 1), (fork, -1)], MIN, 2)
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.max_deterministic_time = budget
    params.max_time_in_seconds = WALL_BACKSTOP
    params.stop_after_root_propagation = query in ("unrestricted_lag_challenge", "h53_lag_challenge")
    status = solver.solve(to_solver_model(model))
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    name = solver.status_name(status)
    witness_lag = witness_horizon = None
    if response.solution:
        point = list(response.solution)
        require(not replay(model, point)["violations"], "probe witness failed full source replay")
        witness_lag = point[join] - point[fork]
        witness_horizon = point[next(i for i, v in enumerate(model.variables) if v.name == "makespan")]
    return {
        "arm": arm,
        "query": query,
        "status": name,
        "requested_deterministic_time": budget,
        "consumed_deterministic_time": response.deterministic_time,
        "stopped_on": budget_stop(name, response.deterministic_time, budget, response.wall_time, WALL_BACKSTOP),
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "parameters": str(params),
        "model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        "witness_lag": witness_lag,
        "witness_makespan": witness_horizon,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float)
    args = parser.parse_args()
    require(args.budget is None or 0 < args.budget < math.inf, "budget must be finite and positive")
    raw = read_model(SOURCE)
    require(sha256(raw).hexdigest() == SOURCE_SHA, "native export digest changed")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    lifted, symbols, evidence = append_cut(original)
    print(
        json.dumps(
            {
                "source_sha256": SOURCE_SHA,
                "ortools_version": ortools_version,
                "source_variables": len(original.variables),
                "source_rows": len(original.constraints),
                "path_evidence": evidence,
            }
        ),
        flush=True,
    )
    if args.budget is not None:
        for query in (
            "unrestricted_lag_challenge",
            "unrestricted_full_lag_challenge",
            "h53_lag_challenge",
            "feasible_control",
        ):
            for arm, model in (("baseline", original), ("with_row", lifted)):
                print(json.dumps(probe(model, symbols, arm, query, args.budget)), flush=True)


if __name__ == "__main__":
    main()
