"""Measure necessary startup and drain service with a native witness's instruction modes."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "docs/research/native-proof-strength")]
from endpoint import close_bounds, objective_cap, signed_precedences
from prefix import CAPACITY, project, task_list
from scripts.research.cpsat_schedule_crossover import verify_assignment


def fixed_service(raw, values, horizon):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    verify_assignment(source, values)
    clocks = len(source.variables)
    if len(values) != clocks:
        raise ValueError("witness has a different number of variables")
    objective_cap(source, horizon)
    booleans = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}

    def present(literal):
        return values[max(literal, ~literal)] == int(literal >= 0)

    issues = [(engine, clock, None) for engine, clock, guard in task_list(source) if guard is None or present(guard)]
    for row in source.constraints:
        if not row.HasField("linear") or not all(present(g) for g in row.enforcement_literal):
            continue
        row.ClearField("enforcement_literal")
        expr = row.linear
        terms = list(zip(expr.vars, expr.coeffs, strict=True))
        if not any(i in booleans for i, _ in terms):
            continue
        offset = sum(k * values[i] for i, k in terms if i in booleans)
        remaining = [(i, k) for i, k in terms if i not in booleans]
        expr.vars[:] = [i for i, _ in remaining]
        expr.coeffs[:] = [k for _, k in remaining]
        expr.domain[:] = [min((1 << 63) - 1, max(-(1 << 63), x - offset)) for x in expr.domain]

    _, bounds, arcs, guarded = signed_precedences(source)
    for target, arms in guarded.items():
        for literal, predecessors in arms.items():
            if present(literal):
                arcs[target].update(predecessors)
    bounds = close_bounds(bounds, arcs, {})
    if any(bounds[c] < 0 or -bounds[clocks + c] >= horizon for _, c, _ in issues):
        raise ValueError("a retained issue can lie outside the target calendar")
    return source, issues, bounds, arcs


def price(source, issues, bounds, arcs, values, horizon, width, *, drain=False, advance=None, budget=1):
    n = len(source.variables)
    bounds = list(bounds)
    if advance is not None:
        for _, c, _ in issues:
            bounds[c] = max(bounds[c], values[c] - advance)
        bounds = close_bounds(bounds, arcs, {})
    if drain:
        # Reflect every arithmetic clock to y=H-1-x; differences preserve their sign-reversed graph.
        bounds = [horizon - 1 + v for v in bounds[n:]] + [v - (horizon - 1) for v in bounds[:n]]
        arcs = {t - n: {(j - n, lag) for j, lag in terms} for t, terms in arcs.items() if t >= n}
    symbols = {}
    model = project(source, bounds, arcs, {}, issues, width, {}, artifacts=symbols)
    model.maximize(sum(v for (i, _), v in symbols["issues"].items() if issues[i][0] == "cumul_valu"))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        raise ValueError(f"frontier not closed within budget: {solver.status_name(status)}")
    return {
        "side": "drain" if drain else "startup",
        "width": width,
        "maximum_advance": advance,
        "vector_issue_upper": round(solver.best_objective_bound),
        "deterministic_time": solver.response_proto.deterministic_time,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("witness", type=Path)
    parser.add_argument("--cap", type=int, required=True)
    parser.add_argument("--startup", type=int, default=4)
    parser.add_argument("--drain", type=int, default=3)
    args = parser.parse_args()
    src = args.model.read_bytes()
    sample = args.witness.read_bytes()
    values = json.loads(sample)
    if not 0 < args.startup < args.cap or not 0 < args.drain <= args.cap - args.startup:
        raise ValueError("startup and drain must be nonempty and disjoint")
    source, issues, bounds, arcs = fixed_service(src, values, args.cap)
    base = (source, issues, bounds, arcs, values, args.cap)
    checks = [
        price(*base, args.startup),
        price(*base, args.drain, drain=True),
        price(*base, args.startup, advance=1),
        price(*base, args.startup, advance=2),
    ]
    counts = Counter(engine for engine, _, _ in issues)
    print(
        json.dumps(
            {
                "model_sha256": sha256(src).hexdigest(),
                "witness_sha256": sha256(sample).hexdigest(),
                "target": args.cap,
                "scope": "all Boolean variables fixed to supplied witness",
                "active_issues": counts,
                "available_vector_idle": CAPACITY["cumul_valu"] * args.cap - counts["cumul_valu"],
                "checks": checks,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
