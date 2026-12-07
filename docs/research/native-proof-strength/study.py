"""Reproduce endpoint bounds and optional matched full-model cutoff solves."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import objective_cap, read_model, require, tighten

HERE = Path(__file__).resolve().parent


def reports(script, raw, horizon, *args):
    process = subprocess.run(
        [sys.executable, str(HERE / script), "-", "--horizon", str(horizon), *args],
        check=True,
        input=raw,
        capture_output=True,
    )
    rows = [json.loads(line) for line in process.stdout.splitlines() if line]
    digest = hashlib.sha256(raw).hexdigest()
    require(rows and all(row.get("source_sha256") == digest for row in rows), f"{script}: proof source digest mismatch")
    return rows


def certificate(source, horizon, width):
    return certificate_for_snapshot(read_model(source), horizon, width)


def certificate_for_snapshot(raw, horizon, width):
    require(1 <= width <= horizon - 3, "head and drain must be disjoint")
    (endpoint,) = reports("endpoint.py", raw, horizon)
    (drain,) = reports("drain.py", raw, horizon)
    prefix = reports("prefix.py", raw, horizon, "--width", str(width), "--deterministic-time", "3")
    required = endpoint["required_arithmetic_lanes"]
    require(drain["required_arithmetic_lanes"] == required, "arithmetic core mismatch")
    upper = (
        prefix[-1]["upper"]
        + (horizon - width - 3) * endpoint["weighted_lanes_per_tick"]
        + drain["three_clock_arithmetic_upper"]
    )
    return dict(endpoint=endpoint, drain=drain, prefix=prefix, combined_upper=upper, deficit=required - upper)


def solve(source, arm):
    raw = read_model(source)
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    clock = objective_cap(proto, 882)
    if arm == "domains":
        _, _, bounds, _, _, _ = tighten(proto)
        n = len(proto.variables)
        for i, variable in enumerate(proto.variables):
            domain = list(variable.domain)
            kept = []
            for a, b in zip(domain[::2], domain[1::2], strict=True):
                a, b = max(a, bounds[i]), min(b, -bounds[n + i])
                if a <= b:
                    kept.extend([a, b])
            require(kept, "derived empty variable domain")
            del variable.domain[:]
            variable.domain.extend(kept)
    if arm in ("endpoint", "combined"):
        if arm == "endpoint":
            (result,) = reports("endpoint.py", raw, 880)
            deficit = result["deficit"]
            bound = 881
        else:
            deficit = certificate_for_snapshot(raw, 881, 3)["deficit"]
            bound = 882
        require(deficit > 0, "certificate did not exclude the preceding horizon")
        row = proto.constraints.add()
        row.name = "verified_endpoint_lower_bound"
        row.linear.vars.append(clock)
        row.linear.coeffs.append(1)
        row.linear.domain.extend([bound, (1 << 63) - 1])
    from scripts.research.cpsat_proto_ops import to_solver_model

    model = to_solver_model(proto)
    error = model.validate()
    require(not error, error)
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.randomize_search = True
    params.interleave_search = True
    params.linearization_level = 2
    params.cp_model_probing_level = 2
    params.max_deterministic_time = 16
    params.max_time_in_seconds = 1200
    status = solver.solve(model)
    result = solver.response_proto
    return dict(
        source_sha256=hashlib.sha256(raw).hexdigest(),
        arm=arm,
        status=solver.status_name(status),
        bound=result.best_objective_bound,
        objective=result.objective_value if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        branches=result.num_branches,
        conflicts=result.num_conflicts,
        lp_iterations=result.num_lp_iterations,
        integer_propagations=result.num_integer_propagations,
        deterministic_time=result.deterministic_time,
        deterministic_budget=16,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--solve", choices=["control", "domains", "endpoint", "combined"])
    parser.add_argument("--horizon", type=int, default=881)
    parser.add_argument("--width", type=int, default=3)
    args = parser.parse_args()
    data = solve(args.source, args.solve) if args.solve else certificate(args.source, args.horizon, args.width)
    print(json.dumps(data, sort_keys=True))


if __name__ == "__main__":
    main()
