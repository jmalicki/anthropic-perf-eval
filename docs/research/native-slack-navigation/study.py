"""Expose exact full-model vector slack and test a fixed search on it."""

import argparse
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.cpsat_schedule_crossover import verify_assignment
from scripts.research.solver_budget import budget_stop

SOURCE_SHA = "402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6"
MIN, MAX = -(1 << 63), (1 << 63) - 1


def coordinates(raw, *, priority=False):
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("expected the checked two-row #554 export")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    names = {v.name: i for i, v in enumerate(proto.variables) if v.name in ("makespan", "total_shifted_ops")}
    if set(names) != {"makespan", "total_shifted_ops"}:
        raise ValueError("missing makespan or shift counter")
    m, s = names["makespan"], names["total_shifted_ops"]
    rows = [r for r in proto.constraints if r.name == "relative_global_vector_service"]
    if len(rows) != 1 or rows[0].enforcement_literal or not rows[0].HasField("linear"):
        raise ValueError("missing unguarded global vector row")
    source = rows[0].linear
    terms = list(zip(source.vars, source.coeffs, strict=True))
    modes = [i for i, coef in terms if coef == -1]
    if (
        list(source.domain) != [6197, MAX]
        or len(modes) != 323
        or len(set(modes)) != 323
        or sorted((i, k) for i, k in terms if k != -1) != sorted([(m, 6), (s, 1)])
        or any(list(proto.variables[i].domain) != [0, 1] for i in modes)
    ):
        raise ValueError("unsupported two-row vector expression")
    if proto.variables[m].domain[0] < 0 or proto.variables[s].domain[0] < 0:
        raise ValueError("expected nonnegative makespan and shifts")
    hint = hint_values(proto)
    if any(hint[i] is None for i in (m, s, *modes)):
        raise ValueError("missing source hint for a coordinate")
    k_value = sum(hint[i] for i in modes)
    q_value = 6 * hint[m] + hint[s] - k_value - 6197
    if q_value < 0:
        raise ValueError("hint violates vector row")
    k = len(proto.variables)
    proto.variables.add(name="navigation_optional_count", domain=[0, len(modes)])
    q = len(proto.variables)
    q_max = 6 * proto.variables[m].domain[-1] + proto.variables[s].domain[-1] - 6197
    if q_max < q_value:
        raise ValueError("invalid slack domain")
    proto.variables.add(name="navigation_vector_slack", domain=[0, q_max])
    proto.solution_hint.vars.extend([k, q])
    proto.solution_hint.values.extend([k_value, q_value])
    row = proto.constraints.add(name="navigation_count_equality").linear
    row.vars.extend([k, *modes])
    row.coeffs.extend([1, *([-1] * len(modes))])
    row.domain.extend([0, 0])
    row = proto.constraints.add(name="navigation_slack_equality").linear
    row.vars.extend([q, m, s, k])
    row.coeffs.extend([1, -6, -1, 1])
    row.domain.extend([-6197, -6197])
    if priority:
        old = list(proto.search_strategy)
        del proto.search_strategy[:]
        for v in (q, k):
            strategy = proto.search_strategy.add()
            strategy.variable_selection_strategy = cp_model_pb2.DecisionStrategyProto.CHOOSE_FIRST
            strategy.domain_reduction_strategy = cp_model_pb2.DecisionStrategyProto.SELECT_MIN_VALUE
            strategy.exprs.add(vars=[v], coeffs=[1])
        for strategy in old:
            proto.search_strategy.add().CopyFrom(strategy)
    return proto, {
        "m": m,
        "s": s,
        "k": k,
        "q": q,
        "k_hint": k_value,
        "q_hint": q_value,
        "q_max": q_max,
        "optional_modes": len(modes),
        "original_strategies": len(proto.search_strategy) - (2 if priority else 0),
    }


def write_candidate(output, source_sha256, values):
    """Create a candidate only if the destination does not already exist."""
    with output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps({"source_sha256": source_sha256, "values": values}) + "\n")


def run(raw, arm, budget, cutoff, output):
    source_sha256 = hashlib.sha256(raw).hexdigest()
    if source_sha256 != SOURCE_SHA:
        raise ValueError("expected the checked two-row #554 export")
    if arm == "raw":
        proto = cp_model_pb2.CpModelProto.FromString(raw)
        meta = None
    else:
        proto, meta = coordinates(raw, priority=arm == "fixed")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    makespan = next(i for i, v in enumerate(proto.variables) if v.name == "makespan")
    if cutoff:
        row = proto.constraints.add(name="navigation_h882").linear
        row.vars.append(makespan)
        row.coeffs.append(1)
        row.domain.extend([MIN, 882])
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 1200
    p.absolute_gap_limit = 0
    p.relative_gap_limit = 0
    p.mip_compute_true_objective_bound = True
    if arm == "fixed":
        p.search_branching = cp_model.FIXED_SEARCH
        p.instantiate_all_variables = True
    observed = []

    def record_bound(value):
        observed.append(value)

    solver.best_bound_callback = record_bound

    class Capture(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.events = []

        def on_solution_callback(self):
            self.events.append(
                {
                    "objective": self.objective_value,
                    "bound": self.best_objective_bound,
                    "dtime": self.deterministic_time,
                }
            )

    callback = Capture()
    model = to_solver_model(proto)
    error = model.validate()
    if error:
        raise ValueError(error)
    status = solver.status_name(solver.solve(model, callback))
    r = solver.response_proto
    result = {
        "arm": arm,
        "cutoff": 882 if cutoff else None,
        "status": status,
        "dtime": r.deterministic_time,
        "budget": budget,
        "stop": budget_stop(status, r.deterministic_time, budget, r.wall_time, 1200),
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "lp_iterations": r.num_lp_iterations,
        "incumbent": r.objective_value if status in ("OPTIMAL", "FEASIBLE") else None,
        "bound": r.best_objective_bound if status in ("OPTIMAL", "FEASIBLE") else (observed[-1] if observed else None),
        "source_sha256": source_sha256,
        "model_sha256": hashlib.sha256(proto.SerializeToString(deterministic=True)).hexdigest(),
        "params": str(p),
        "coordinates": meta,
        "solutions": callback.events,
    }
    if status in ("OPTIMAL", "FEASIBLE"):
        values = list(r.solution)[: len(original.variables)]
        verify_assignment(original, values)
        if cutoff and values[makespan] > 882:
            raise ValueError("cutoff violation")
        result["source_verified"] = True
        if cutoff:
            write_candidate(output, source_sha256, values)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--arm", choices=("raw", "coords", "fixed"), required=True)
    p.add_argument("--budget", type=float, default=4)
    p.add_argument("--cutoff", action="store_true")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.output.exists():
        p.error("candidate output must not exist")
    print(json.dumps(run(args.source.read_bytes(), args.arm, args.budget, args.cutoff, args.output)), flush=True)


if __name__ == "__main__":
    main()
