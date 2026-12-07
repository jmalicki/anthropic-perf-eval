"""Reconstruct the restricted no-new-offer experiment and replay its assignment."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from expanded_floor import require, verify_with_exactly_one
from optimizer import MAX, linear
from prefix import task_list
from scripts.research.cpsat_schedule_crossover import hint_values

HERE = Path(__file__).resolve().parent
SOLUTION_SHA = "3a8840a76ac9d2cab07ca8e6300a1af3d35ec923cea818ac62adb0a278412d9e"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def construct(raw, receipt):
    require(digest(raw) == receipt["source"], "source mismatch")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    linear(model, "expanded_weighted_core_floor_882", [(model.objective.vars[0], 1)], 882, MAX)
    require(digest(model.SerializeToString(deterministic=True)) == receipt["floor_model"], "floor model mismatch")
    groups = [list(c.exactly_one.literals) for c in model.constraints if c.HasField("exactly_one")]
    require(len(groups) == receipt["fixed_new_offers"] == 124, "offer count changed")
    choices = []
    for j, group in enumerate(groups):
        require(len(group) == 2 and all(lit >= 0 for lit in group), "unexpected alternative group")
        a, b = group
        require(model.variables[a].name == f"alt_{j}_0" and model.variables[b].name == f"alt_{j}_1", "arms changed")
        choices.append(b)
    linear(model, "retain_original_affine_select_modes", [(i, 1) for i in choices], 0, 0)
    require(digest(model.SerializeToString(deterministic=True)) == receipt["ablation_model"], "ablation model mismatch")
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="rerun the 4d arm using the shared solver slot")
    args = parser.parse_args()
    receipt = json.loads((HERE / "offer-ablation.json").read_bytes())
    raw = gzip.decompress((HERE / "model.pb.gz").read_bytes())
    model = construct(raw, receipt)
    packed = gzip.decompress((HERE / "offer-ablation-solution.json.gz").read_bytes())
    require(digest(packed) == SOLUTION_SHA, "assignment snapshot changed")
    values = json.loads(packed)
    reference = hint_values(cp_model_pb2.CpModelProto.FromString(raw))
    reference_bytes = json.dumps(reference, separators=(",", ":")).encode()
    match = json.loads((HERE / "matched-882-d4.json").read_bytes())
    require(digest(reference_bytes) == match["with_floor"]["assignment_sha256"], "reference assignment changed")
    verify_with_exactly_one(model, values)
    require(values[model.objective.vars[0]] == receipt["objective"] == 883, "objective mismatch")
    changed = [i for i, (a, b) in enumerate(zip(reference, values, strict=True)) if a != b]
    require(
        len(changed) == 126 and all(model.variables[i].name.startswith("live_size_") for i in changed),
        "assignment differences changed",
    )
    changed_presence = moved = 0
    for _, clock, guard in task_list(model):

        def present(v):
            return True if guard is None else bool(v[guard] if guard >= 0 else 1 - v[~guard])

        a, b = present(reference), present(values)
        changed_presence += a != b
        moved += a and b and reference[clock] != values[clock]
    require(changed_presence == moved == 0, "active issue changed")
    print("Restricted model and archived 883 assignment replayed; 126 auxiliary coordinates differ")
    if args.run:
        import ortools
        from ortools.sat.python import cp_model
        from scripts.research.cpsat_proto_ops import to_solver_model

        require(ortools.__version__ == match["ortools"], "OR-Tools version differs")
        solver = cp_model.CpSolver()
        solver.parameters.parse_text_format(match["with_floor"]["params"])
        require(str(solver.parameters) == match["with_floor"]["params"], "parameters changed")
        status = solver.solve(to_solver_model(model))
        response = solver.response_proto
        print(
            json.dumps(
                {
                    "status": solver.status_name(status),
                    "objective": response.objective_value,
                    "bound": response.best_objective_bound,
                    "deterministic_time": response.deterministic_time,
                    "branches": response.num_branches,
                    "conflicts": response.num_conflicts,
                    "lp_iterations": response.num_lp_iterations,
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
