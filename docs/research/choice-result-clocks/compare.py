"""Measure shared result readiness on unchanged native schedule/choice exports."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab._model import load_model, validate_budget
from cpsat_lab.choice_readiness import factor_choice_readiness

HERE = Path(__file__).resolve().parent
SOURCES = {
    "reduced": HERE.parent / "late-bit-affine-join" / "open.pb.gz",
    "full": HERE.parent / "native-affine-expanded" / "model.pb.gz",
}


def fixed_choices(model, arm):
    choices = [
        tuple(row.exactly_one.literals)
        for row in model.constraints
        if row.name.startswith("alt_one_") and row.HasField("exactly_one")
    ]
    if arm == "open":
        return
    pos = {"original": 0, "forced": 1}[arm]
    for pair in choices:
        if len(pair) != 2 or min(pair) < 0:
            raise ValueError("expected native pair of positive implementation literals")
        row = model.constraints.add().linear
        row.vars.append(pair[pos])
        row.coeffs.append(1)
        row.domain.extend((1, 1))


def prepare(data, encoding):
    if encoding == "source":
        return cp_model_pb2.CpModelProto.FromString(data), ()
    return factor_choice_readiness(data, equality=encoding == "equal")


def proved_source(source):
    sys.path.insert(0, str(HERE.parent / "late-bit-load-precedence"))
    from check import prove

    clocks = json.loads((HERE.parent / "late-bit-load-precedence" / "load-122.json").read_text())
    proto, _, proof = prove(source, "open", clocks)
    directory = HERE.parent / "native-load-order-repair"
    donor = json.loads(gzip.decompress((directory / "assignments.json.gz").read_bytes()))["positive_work"]
    receipt = json.loads((directory / "physical.json").read_bytes())
    if receipt["model_sha256"] != proof["source_sha256"] or len(donor) != len(proto.variables):
        raise ValueError("assignment targets a different compiler export")
    (objective,) = proto.objective.vars
    if donor[objective] != receipt["replay"]["cycles"]:
        raise ValueError("wrong donor makespan")
    proto.ClearField("solution_hint")
    proto.solution_hint.vars.extend(range(len(donor)))
    proto.solution_hint.values.extend(donor)
    row = proto.constraints.add(name="proved_load_window_floor").linear
    row.vars.append(objective)
    row.coeffs.append(1)
    row.domain.extend((proof["bound"], (1 << 63) - 1))
    return proto.SerializeToString(deterministic=True), proof["bound"], donor[objective]


def solve(source, encoding, arm, budget):
    proto, groups = prepare(source, encoding)
    fixed_choices(proto, arm)
    model = load_model(proto)
    problem = model.validate()
    if problem:
        raise ValueError(problem)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.linearization_level = 2
    status = solver.solve(model)
    if status in (cp_model.MODEL_INVALID, cp_model.INFEASIBLE):
        raise ValueError("native arm unexpectedly rejected: " + solver.status_name(status))
    has = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    # Verify the exact removed source relations on every returned extension.
    if has:
        values = solver.response_proto.solution
        for group in groups:
            chosen = [
                j
                for j, literal in enumerate(group.guards)
                if (values[literal] if literal >= 0 else not values[-literal - 1])
            ]
            if len(chosen) != 1:
                raise ValueError("invalid implementation selection")
            producer, lag = group.producers[chosen[0]]
            if any(values[target] < values[producer] + lag for target in group.readers):
                raise ValueError("returned solution violates original source rows")
    return {
        "encoding": encoding,
        "arm": arm,
        "budget": budget,
        "groups": len(groups),
        "active_rows_saved": sum(g.saving for g in groups),
        "variables": len(proto.variables),
        "bounds": [solver.best_objective_bound, solver.objective_value if has else None],
        "status": solver.status_name(status),
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "deterministic": solver.response_proto.deterministic_time,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", choices=SOURCES, default="reduced")
    parser.add_argument("--budget", type=float, default=3)
    parser.add_argument(
        "--arms", nargs="+", default=["original", "forced", "open"], choices=["original", "forced", "open"]
    )
    parser.add_argument("--proved", action="store_true", help="apply the 123-cycle proof and replayed 127-cycle hint")
    args = parser.parse_args()
    validate_budget(args.budget)
    source = gzip.decompress(SOURCES[args.size].read_bytes())
    original_digest = sha256(source).hexdigest()
    seed = None
    if args.proved:
        if args.size != "reduced" or args.arms != ["open"]:
            parser.error("the checked 127-cycle donor applies to the reduced open arm")
        source, floor, incumbent = proved_source(source)
        seed = [floor, incumbent]
    print(
        json.dumps(
            {
                "source_sha256": original_digest,
                "tested_source_sha256": sha256(source).hexdigest(),
                "initial_proved_bound_and_replayed_hint": seed,
                "ortools": ortools.__version__,
                "workers": 1,
                "seed": 0,
                "linearization_level": 2,
                "results": [
                    solve(source, encoding, arm, args.budget)
                    for arm in args.arms
                    for encoding in ("source", "equal", "lower")
                ],
            },
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
