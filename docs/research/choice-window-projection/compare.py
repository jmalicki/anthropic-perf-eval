"""Compare an implied load-window floor on the archived native scheduling objectives."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2 as pb
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.choice_windows import choice_window_bound


HERE = Path(__file__).resolve().parent
SOURCES = HERE.parent / "late-bit-affine-join"


def formulation(source, proof, encoding):
    model = load_model(source)
    end = model.get_int_var_from_proto_index(proof["end"])
    if encoding == "baseline":
        return model
    model.add(end >= proof["end_floor"])
    if encoding == "floor":
        return model
    clocks = [
        model.get_int_var_from_proto_index(source.constraints[i].interval.start.vars[0]) for i in proof["intervals"]
    ]
    for clock in clocks:
        model.add(clock >= proof["release"])
        model.add(end >= clock + proof["finish_lag"])
    if encoding == "span":
        lo = min(source.variables[clock.index].domain[0] for clock in clocks)
        hi = max(source.variables[clock.index].domain[-1] for clock in clocks)
        first = model.new_int_var(lo, hi, "cohort_first")
        last = model.new_int_var(lo, hi, "cohort_last")
        model.add_min_equality(first, clocks)
        model.add_max_equality(last, clocks)
        model.add(last - first >= (len(clocks) - 1) // proof["capacity"])
    return model


def run(arm, budget, encodings):
    validate_budget(budget)
    stem = "raw" if arm == "raw" else "open"
    data = gzip.decompress((SOURCES / f"{stem}.pb.gz").read_bytes())
    model = pb.CpModelProto.FromString(data)
    (end,) = model.objective.vars
    groups = [i for i, row in enumerate(model.constraints) if row.HasField("exactly_one")]
    (load,) = [i for i, row in enumerate(model.constraints) if row.name == "cumul_load"]
    bound = choice_window_bound(data, end=end, cumulative=load, exactly_one=groups)
    if arm in ("original", "forced"):
        for i in groups:
            terms = model.constraints[i].exactly_one.literals
            v = terms[int(arm == "forced")]
            row = model.constraints.add().linear
            row.vars.append(v)
            row.coeffs.append(1)
            row.domain.extend([1, 1])
    header = {
        "arm": arm,
        "source_sha256": sha256(data).hexdigest(),
        "bound": bound,
        "ortools": ortools.__version__,
        "workers": 1,
        "seed": 0,
        "deterministic_budget": budget,
        "linearization_level": 2,
    }
    for encoding in encodings:
        candidate = formulation(model, bound, encoding)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = budget
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        seen_bounds = []
        solver.best_bound_callback = seen_bounds.append
        status = solver.solve(candidate)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        r = solver.response_proto
        solved = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
        outcome = {
            "status": solver.status_name(status),
            "objective": int(r.solution[end]) if solved else None,
            "bound": r.best_objective_bound if solved else (seen_bounds[-1] if seen_bounds else None),
            "deterministic_time": r.deterministic_time,
            "branches": r.num_branches,
            "conflicts": r.num_conflicts,
            "alternative_count": sum(r.solution[model.constraints[i].exactly_one.literals[1]] for i in groups)
            if solved
            else None,
            "assignment_sha256": sha256(
                json.dumps(list(r.solution)[: len(model.variables)], separators=(",", ":")).encode()
            ).hexdigest()
            if solved
            else None,
        }
        print(json.dumps({**header, "encoding": encoding, "result": outcome}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=["raw", "original", "forced", "open", "all"], default="all")
    parser.add_argument("--budget", type=float, default=3)
    parser.add_argument(
        "--encoding",
        action="append",
        choices=["baseline", "floor", "windows", "span"],
        help="Repeat to compare multiple formulations. Defaults to baseline and floor.",
    )
    args = parser.parse_args()
    for arm in ("raw", "original", "forced", "open") if args.arm == "all" else (args.arm,):
        run(arm, args.budget, args.encoding or ("baseline", "floor"))
