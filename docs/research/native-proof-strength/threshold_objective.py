"""Compare native makespan optimization with a band of exact threshold literals."""

import argparse
import hashlib
import json
from pathlib import Path

import ortools
from endpoint import read_model, require
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model


def makespan_index(model):
    objective = model.objective
    require(len(objective.vars) == 1, "expected one makespan objective variable")
    clock = objective.vars[0]
    require(
        0 <= clock < len(model.variables)
        and model.variables[clock].name == "makespan"
        and objective == cp_model_pb2.CpObjectiveProto(vars=[clock], coeffs=[1], scaling_factor=1),
        "expected the unscaled, unrestricted makespan minimization objective",
    )
    return clock


def linear(model, name, clock, low, high, guard=None):
    row = model.constraints.add(name=name)
    if guard is not None:
        row.enforcement_literal.append(guard)
    row.linear.vars.append(clock)
    row.linear.coeffs.append(1)
    row.linear.domain.extend([low, high])


def add_max(model, name, target, sign, clock, slope, offset, floor):
    row = model.constraints.add(name=name).lin_max
    row.target.vars.append(target)
    row.target.coeffs.append(sign)
    expression = row.exprs.add(offset=offset)
    expression.vars.append(clock)
    expression.coeffs.append(slope)
    row.exprs.add(offset=floor)


def encode(model, lower, upper):
    """Replace the makespan objective in place and return horizon -> signed m <= horizon literal."""
    clock = makespan_index(model)
    domain = model.variables[clock].domain
    lo, hi = domain[0], domain[-1]
    require(lo <= lower < upper <= hi, "threshold band must be inside the makespan domain hull")
    require(int(float(lo)) == lo, "makespan lower endpoint must be exactly representable in the objective offset")
    require(hi - lo <= cp_model.INT_MAX, "makespan domain span overflows the objective")
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True)).get(clock)

    objective = model.objective
    objective.Clear()
    objective.scaling_factor = 1
    objective.offset = lo

    def term(name, width, hinted):
        index = len(model.variables)
        model.variables.add(name=name, domain=[0, width])
        objective.vars.append(index)
        objective.coeffs.append(1)
        if hinted is not None:
            model.solution_hint.vars.append(index)
            model.solution_hint.values.append(hinted)
        return index

    if lo < lower:
        # -low_part = max(lo - m, lo - lower)
        left = term("makespan_below_band", lower - lo, min(hint, lower) - lo if hint is not None else None)
        add_max(model, "makespan_lower_residual", left, -1, clock, -1, lo, lo - lower)

    horizons = {}
    for horizon in range(lower, upper):
        late = term(f"makespan_gt_{horizon}", 1, int(hint > horizon) if hint is not None else None)
        linear(model, "makespan_after_threshold", clock, horizon + 1, hi, late)
        linear(model, "makespan_through_threshold", clock, lo, horizon, ~late)
        horizons[horizon] = ~late

    if upper < hi:
        right = term("makespan_above_band", hi - upper, max(hint - upper, 0) if hint is not None else None)
        add_max(model, "makespan_upper_residual", right, 1, clock, 1, -upper, 0)
    return horizons


def solve(proto, *, clock, deterministic_budget, core):
    from cpsat_lab._model import load_model, validate_budget

    validate_budget(deterministic_budget)
    model = load_model(proto)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.absolute_gap_limit = 0
    solver.parameters.relative_gap_limit = 0
    solver.parameters.max_deterministic_time = deterministic_budget
    solver.parameters.optimize_with_core = core
    bound = None

    def on_bound(value):
        nonlocal bound
        bound = value

    solver.best_bound_callback = on_bound
    status = solver.solve(model)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    feasible = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    makespan = response.solution[clock] if feasible else None
    if feasible:
        require(response.objective_value == float(makespan), "solver objective differs from the source makespan")
    return dict(
        status=solver.status_name(status),
        makespan=makespan,
        bound=response.best_objective_bound if feasible else bound,
        objective=response.objective_value if feasible else None,
        deterministic_time=response.deterministic_time,
        branches=response.num_branches,
        conflicts=response.num_conflicts,
        lp_iterations=response.num_lp_iterations,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--band", type=int, nargs=2, metavar=("LOWER", "UPPER"))
    parser.add_argument("--certify-native-lower", action="store_true")
    parser.add_argument("--core", action="store_true")
    parser.add_argument("--budget", type=float, default=8)
    args = parser.parse_args()
    raw = read_model(args.source)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    clock = makespan_index(model)
    bound = None
    if args.certify_native_lower:
        from study import certificate_for_snapshot

        certificate = certificate_for_snapshot(raw, 881, 3)
        require(certificate["deficit"] > 0, "certificate did not exclude makespans through 881")
        bound = 882
        linear(model, "verified_endpoint_lower_bound", clock, bound, cp_model.INT_MAX)
    if args.band:
        encode(model, *args.band)
    print(
        json.dumps(
            dict(
                source_sha256=hashlib.sha256(raw).hexdigest(),
                model_sha256=hashlib.sha256(model.SerializeToString(deterministic=True)).hexdigest(),
                makespan_domain=list(model.variables[clock].domain),
                band=args.band,
                certified_lower=bound,
                core=args.core,
                deterministic_budget=args.budget,
                ortools_version=ortools.__version__,
                **solve(model, clock=clock, deterministic_budget=args.budget, core=args.core),
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
