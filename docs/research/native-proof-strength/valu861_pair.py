"""Certify and probe a guarded two-bundle ALU capacity lag at VALU tick 861."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import objective_cap, read_model, require
from joint_flow import replay
from one_tick_retiming import DONOR, HERE, SOURCE, strongest_path, unconditional_arcs
from optimizer import MAX, MIN, linear
from prefix import CAPACITY, task_list
from scripts.research.cpsat_proto_ops import to_solver_model


def prove(source, donor):
    by_name = {variable.name: i for i, variable in enumerate(source.variables)}
    origin, target = [by_name[name] for name in ("c11001", "completion_c11095")]
    shifts = [by_name[f"shift_{op}"] for op in (11093, 11094)]
    raw = {}
    for i, constraint in enumerate(source.constraints):
        row = constraint.linear
        if not constraint.HasField("linear") or len(row.vars) != 2 or list(row.coeffs) != [1, -1]:
            continue
        raw[row.vars[1], row.vars[0], tuple(constraint.enforcement_literal), row.domain[0]] = i
    tasks = task_list(source)
    arcs, lane_ids = [], set()
    for op, guard in zip((11093, 11094), shifts, strict=True):
        lanes = [by_name[f"alu_c{op}_{lane}"] for lane in range(8)]
        for j, issue in enumerate(lanes):
            successor = by_name[f"alu_c11095_{j}"]
            require(tasks.count(("cumul_alu", issue, guard)) == 1 and issue not in lane_ids, "unexpected source lane")
            path = [raw[origin, issue, (), 1], raw[issue, successor, (guard,), 1], raw[successor, target, (), 0]]
            lane_ids.add(issue)
            arcs.append(path)
    require(
        len(lane_ids) == 16 and CAPACITY["cumul_alu"] == 12, "expected two complete ALU bundles and native capacity"
    )
    unconditional = strongest_path(origin, target, unconditional_arcs(source, donor))
    require(sum(arc[2] for arc in unconditional) >= 1, "missing lag in the unshifted arm")
    # Each selected lane is in [origin+1,target-1]. One bundle needs
    # at least one integer date, and both bundles need at least two.
    return origin, target, shifts, {"paths": arcs, "unconditional_path": unconditional, "lane_count": len(lane_ids)}


def run(source, donor, measure, export):
    origin, target, shifts, evidence = prove(source, donor)
    augmented = cp_model_pb2.CpModelProto()
    augmented.CopyFrom(source)
    linear(augmented, "alu_pair_completion_lag", [(target, 1), (origin, -1), *((g, -1) for g in shifts)], 1, MAX)
    require(not replay(augmented, donor)["violations"], "augmented source rejected incumbent")
    candidate = augmented.SerializeToString(deterministic=True)
    print(
        json.dumps(
            {
                "source_sha256": SOURCE,
                "candidate_sha256": sha256(candidate).hexdigest(),
                "evidence": evidence,
            }
        ),
        flush=True,
    )
    if export is not None:
        with export.open("xb") as output:
            output.write(candidate)
    if not measure:
        return
    for name, model in (("original", source), ("lifted", augmented)):
        objective_cap(model, 882)
        model.ClearField("objective")
        model.ClearField("solution_hint")
        for g in shifts:
            linear(model, "force_pair_shift", [(g, 1)], 1, 1)
        linear(model, "challenge_lag_at_most_two", [(target, 1), (origin, -1)], MIN, 2)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = 2
        solver.parameters.stop_after_root_propagation = True
        status = solver.solve(to_solver_model(model))
        require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
        print(
            json.dumps(
                {
                    "arm": name,
                    "status": solver.status_name(status),
                    "deterministic_time": solver.response_proto.deterministic_time,
                    "branches": solver.num_branches,
                    "conflicts": solver.num_conflicts,
                    "model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--export", type=Path, help="write the uncapped model with the original objective")
    args = parser.parse_args()
    raw = read_model(HERE / "native-control.pb.gz")
    assignment = read_model(HERE.parent / "native-middle-shifts/donor-905.json.gz")
    require(sha256(raw).hexdigest() == SOURCE and sha256(assignment).hexdigest() == DONOR, "source or donor mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    values = json.loads(assignment)
    require(not replay(source, values)["violations"], "donor replay rejected")
    run(source, values, args.measure, args.export)
