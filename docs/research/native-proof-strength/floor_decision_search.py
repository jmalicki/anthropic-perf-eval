"""Test feasibility at a source-certified floor, with two implementation search objectives."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import load_model
from endpoint import objective_cap, require
from fixed_implementation_retiming import implementation
from joint_flow import hint_values, replay
from mandatory_issue_window import certify
from optional_pair_reduced_calibration import EXPORTS, make_candidate
from prefix import task_list
from staged_compiler_proof import bounded, model_hash, optimize
from threshold_objective import makespan_index


def attempt(search, goal, horizon, modes, hint, arm, seed, remaining):
    trial = cp_model_pb2.CpModelProto()
    trial.CopyFrom(search)
    require(objective_cap(trial, horizon) == goal, "cutoff changed objective clock")
    trial.ClearField("objective")
    if arm == "minimum_edits":
        obj = trial.objective
        obj.scaling_factor = 1
        obj.offset = sum(hint[i] for i in modes)
        obj.vars.extend(modes)
        obj.coeffs.extend(1 - 2 * hint[i] for i in modes)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = seed
    p.max_deterministic_time = remaining
    p.absolute_gap_limit = p.relative_gap_limit = 0
    p.mip_compute_true_objective_bound = True
    p.stop_after_first_solution = True
    status = solver.solve(load_model(trial))
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    response = solver.response_proto
    values = list(response.solution)
    rec = dict(
        horizon=horizon,
        query_sha256=model_hash(trial),
        status=solver.status_name(status),
        budget=remaining,
        consumed=response.deterministic_time,
        branches=response.num_branches,
        conflicts=response.num_conflicts,
        lp=response.num_lp_iterations,
    )
    if values:
        rec.update(
            makespan=values[goal],
            mode_changes=sum(hint[i] != values[i] for i in modes),
            assignment_sha256=sha256(json.dumps(values).encode()).hexdigest(),
        )
    return rec, values


def experiment(case, seed, arm, budget, out):
    raw, search, _ = make_candidate(case)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    tasks = task_list(source)
    engines = sorted({e for e, _, g in tasks if g is None})
    cert = max((certify(source, e)[1] for e in engines), key=lambda c: c["floor"])
    target = cert["floor"]
    goal = makespan_index(source)
    hint = hint_values(source)
    require(not replay(source, hint)["violations"], "invalid ordinary input hint")
    modes, _ = implementation(source, tasks, goal)
    calls = []
    used = 0
    upper = hint[goal]
    verifier = None
    while target < upper and used < budget:
        report, values = attempt(search, goal, target, modes, hint, arm, seed, budget - used)
        used += report["consumed"]
        calls.append(report)
        if report["status"] == "INFEASIBLE":
            target += 1
            continue
        if values:
            require(values[goal] == target and not replay(source, values)["violations"], "invalid floor witness")
            upper = target
            (out / f"{case}-{seed}-{arm}.assignment.json").write_text(json.dumps(values))
            if used < budget:
                proof = bounded(source, goal, target)
                proof.ClearField("solution_hint")
                proof.solution_hint.vars.extend(range(len(values)))
                proof.solution_hint.values.extend(values)
                verifier, accepted = optimize(proof, budget - used, seed)
                used += verifier["consumed"]
                if accepted:
                    require(
                        accepted[goal] == upper and not replay(source, accepted)["violations"],
                        "invalid verification response",
                    )
        break
    return dict(
        case=case,
        seed=seed,
        arm=arm,
        budget=budget,
        consumed=used,
        source_sha256=sha256(raw).hexdigest(),
        original_hint=hint[goal],
        source_floor={k: cert[k] for k in ("engine", "floor", "capacity", "count", "release", "finish_lag")},
        lower=target,
        upper=upper,
        calls=calls,
        verifier=verifier,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.mkdir()
    for case in ("native", "sorted"):
        require(case in EXPORTS, "missing compiler fixture")
        for seed in (0, 1):
            for arm in ("minimum_edits", "feasibility"):
                r = experiment(case, seed, arm, 8, args.output)
                (args.output / f"{case}-{seed}-{arm}.json").write_text(json.dumps(r, indent=2) + "\n")
                print(ortools.__version__, case, seed, arm, r["lower"], r["upper"], r["consumed"], flush=True)


if __name__ == "__main__":
    main()
