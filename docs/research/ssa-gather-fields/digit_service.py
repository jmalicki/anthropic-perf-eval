"""Charge optional middle-of-schedule arithmetic on top of the certified endpoint deficit."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from cpsat_lab._model import load_model
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

STUDIES = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(STUDIES / "boolean-digit-choice"), str(STUDIES / "native-proof-strength")]
from choice_lags import add_choice_lags
from endpoint import WEIGHT, resource_issues, tighten
from endpoint_floor import WIDTH, source_floor
from global_service import relative_bounds
from joint_flow import replay


def certify(data):
    p = cp_model_pb2.CpModelProto.FromString(data)
    (goal,) = p.objective.vars
    end = p.variables[goal].domain[-1]
    # Taking the maximum possible source horizon makes this a global cut.
    proof = source_floor(data, "relative stored pointer", end, allow_unowned=True)
    add_choice_lags(p, {i for i, var in enumerate(p.variables) if list(var.domain) == [0, 1]})
    _, _, abs_bound, _, _, absolute = tighten(p)
    hi, rel_bound, _, _, relative = relative_bounds(p, goal)
    abs_issues = resource_issues(p, abs_bound, absolute)
    rel_issues = resource_issues(p, rel_bound, relative)
    weights = Counter()
    for issue in abs_issues:
        if issue.resource in WEIGHT and issue.guard is not None:
            weights[issue.guard] += WEIGHT[issue.resource]
    extra = Counter()
    for a, b in zip(abs_issues, rel_issues, strict=True):
        if (a.interval, a.start, a.resource, a.guard) != (b.interval, b.start, b.resource, b.guard):
            raise ValueError("issue identity changed between release and tail proofs")
        guard = a.guard
        if guard is None or a.resource not in WEIGHT or weights[guard] == weights[~guard]:
            continue
        if a.release >= WIDTH and b.deadline < hi - WIDTH:
            extra[guard] += WEIGHT[a.resource]
    return goal, proof, extra


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--budget", type=float, default=2)
    ap.add_argument("--baseline", action="store_true", help="also solve the unchanged source")
    args = ap.parse_args()
    data = (args.root / "model.pb").read_bytes()
    goal, proof, cost = certify(data)
    rhs = proof["capacity_rhs"]
    arms = ("baseline", "endpoint", "charged") if args.baseline else ("endpoint", "charged")
    for arm in arms:
        p = cp_model_pb2.CpModelProto.FromString(data)
        # Model proto exports a direct makespan in machine ticks. A negative
        # guard is active when its underlying Boolean variable is zero.
        if arm != "baseline":
            row = p.constraints.add().linear
            row.vars.append(goal)
            row.coeffs.append(60)
            lower = rhs
            for lit, c in cost.items() if arm == "charged" else ():
                row.vars.append(max(lit, ~lit))
                row.coeffs.append(-c if lit >= 0 else c)
                if lit < 0:
                    lower += c
            row.domain.extend([lower, 2**63 - 1])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.interleave_search = True
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = args.budget
        status = solver.solve(load_model(p))
        feasible = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        out = args.root / arm
        out.mkdir()
        (out / "model.pb").write_bytes(data)
        selected = []
        if feasible:
            sol = list(solver.response_proto.solution)
            if replay(p, sol)["violations"]:
                raise ValueError("solver assignment violates certified model")
            (out / "solution.json").write_text(json.dumps(sol))
            selected = [
                r.name for r in p.constraints if r.name.startswith("alt_one_") and sol[r.exactly_one.literals[1]]
            ]
        total = sum(cost.values())
        result = dict(
            arm=arm,
            model_sha256=sha256(data).hexdigest(),
            budget=args.budget,
            cycles=solver.objective_value if feasible else None,
            bound=solver.best_objective_bound,
            status=solver.status_name(status),
            selected=selected,
            deterministic_time=solver.response_proto.deterministic_time,
            optional_lanes=total,
            optional_literals=len(cost),
            proof=proof,
        )
        (out / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
        print(arm, result["cycles"], result["bound"], rhs, total, len(cost), flush=True)


if __name__ == "__main__":
    main()
