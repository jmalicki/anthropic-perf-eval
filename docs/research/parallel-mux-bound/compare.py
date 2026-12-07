"""Run matched native solves with an independently checked full assignment and floor."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from profile import cp_model_pb2, derive, solve, cp_model
from scripts.research.cpsat_proto_ops import solve as solve_native
from scripts.research.cpsat_schedule_crossover import verify_assignment


def verify(model, values):
    # The older physical validator predates exactly_one. Validate that row
    # directly and let its checker validate every remaining original row.
    remaining = cp_model_pb2.CpModelProto()
    remaining.CopyFrom(model)
    for row in remaining.constraints:
        if row.HasField("exactly_one"):
            if row.enforcement_literal:
                raise ValueError("unexpected enforced exactly_one")
            choices = [values[l] if l >= 0 else 1 - values[~l] for l in row.exactly_one.literals]
            if sum(choices) != 1:
                raise ValueError(f"invalid exactly_one row {row.name}")
            row.ClearField("exactly_one")
            row.linear.domain.extend([0, 0])
    verify_assignment(remaining, values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "hint", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    raw = args.model.read_bytes()
    hint = json.loads(args.hint.read_bytes())
    model = cp_model_pb2.CpModelProto.FromString(raw)
    (end,) = model.objective.vars
    verify(model, hint)
    cap = hint[end]
    _, master, _, _, _ = derive(raw, cap, 3)
    solver, status = solve(master, 1)
    if status != cp_model.OPTIMAL:
        raise ValueError("unproved bound")
    floor = min(cap + 1, round(solver.objective_value))
    model.ClearField("solution_hint")
    model.solution_hint.vars.extend(range(len(hint)))
    model.solution_hint.values.extend(hint)
    results = []
    for cut in (False, True):
        if cut:
            row = model.constraints.add()
            row.name = "checked_joint_choice_floor"
            row.linear.vars.append(end)
            row.linear.coeffs.append(1)
            row.linear.domain.extend([floor, 2**63 - 1])
        status, obj, bound, response, _ = solve_native(
            model, dtime=args.budget, workers=1, wall=7200, params={"random_seed": 0}
        )
        if status in ("FEASIBLE", "OPTIMAL"):
            verify(model, list(response.solution))
        results.append(
            dict(
                cut=cut,
                status=status,
                cycles=obj,
                bound=bound,
                branches=response.num_branches,
                deterministic_time=response.deterministic_time,
            )
        )
    args.output.write_text(
        json.dumps(
            dict(
                model_sha256=sha256(raw).hexdigest(),
                hint_sha256=sha256(args.hint.read_bytes()).hexdigest(),
                budget=args.budget,
                floor=floor,
                results=results,
            ),
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
