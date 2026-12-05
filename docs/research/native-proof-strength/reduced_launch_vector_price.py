"""Prove a source-derived launch price on the checked reduced compiler export."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab import compare_proof_effort
from cpsat_lab._model import snapshot
from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from endpoint import WEIGHT, read_model, require, tighten
from global_service import relative_bounds
from joint_flow import hint_values, replay
from optimizer import MAX, linear
from prefix import project, task_list
from prefix_idle import check_assignment
from startup_choices import encoding_rows

SOURCE_SHA = "bf81aeb99714e6f6367d2ba326a7f83079e3b78beff29257b252249983a6f05b"
SOURCE_LAUNCH_MAX = 14  # Pinned to the eight archived solves of this exact source.
HERE = Path(__file__).resolve().parent


def projection(raw):
    require(sha256(raw).hexdigest() == SOURCE_SHA, "source mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    boolean = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, boolean)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    symbols = {}
    model = project(source, bounds, ordinary, guarded, tasks, 4, {}, artifacts=symbols)
    encoding = encoding_rows(source, model, symbols["guards"])
    charge = Counter()
    for engine, _, lit in tasks:
        if lit is not None:
            charge[lit] += WEIGHT.get(engine, 0)
    terms = [
        event
        for (i, _), event in symbols["issues"].items()
        if tasks[i][0] == "cumul_valu" and (tasks[i][2] is None or charge[tasks[i][2]] == charge[~tasks[i][2]])
    ]
    early = sorted(
        (bounds[clock], ~guard)
        for engine, clock, guard in tasks
        if engine == "cumul_valu"
        and guard is not None
        and guard < 0
        and source.variables[~guard].name.startswith("shift_")
        and bounds[clock] < 4
    )
    ids = [i for _, i in early[:3]]
    require(
        len(ids) == 3 and len(set(ids)) == 3 and all(i in symbols["guards"] for i in ids), "missing early shift modes"
    )
    return source, boolean, bounds, tasks, model, symbols, terms, ids, encoding


def mask_model(base, symbols, terms, ids, mask):
    model = base.clone()
    for i, value in zip(ids, mask, strict=True):
        model.add(symbols["guards"][i] == value)
    model.maximize(sum(terms))
    return model


def launch(raw):
    source, _, _, _, base, symbols, terms, ids, encoding = projection(raw)
    rows = []
    for mask in product((0, 1), repeat=3):
        model = mask_model(base, symbols, terms, ids, mask)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = 0.5
        status = solver.solve(model)
        require(status == cp_model.OPTIMAL, "incomplete launch mask proof")
        values = list(solver.response_proto.solution)
        check_assignment(model, values)
        require(solver.objective_value == solver.best_objective_bound, "mask bound not optimal")
        require(sum(values[term.index] for term in terms) == solver.objective_value, "mask witness score changed")
        rows.append(
            {
                "mask": list(mask),
                "status": solver.status_name(status),
                "budget": 0.5,
                "deterministic_time": solver.response_proto.deterministic_time,
                "model_sha256": sha256(snapshot(model)).hexdigest(),
                "incumbent": solver.objective_value,
                "bound": solver.best_objective_bound,
            }
        )
    return {
        "source_sha256": SOURCE_SHA,
        "source_domain": list(source.variables[source.objective.vars[0]].domain),
        "width": 4,
        "bit_names": [source.variables[i].name for i in ids],
        "core_vector_events": len(terms),
        "projection_variables": len(base.proto.variables),
        "encoding_rows": encoding,
        "masks": rows,
    }


def construct(raw, receipt):
    source, boolean, bounds, tasks, base, symbols, terms, ids, _ = projection(raw)
    require(
        receipt["source_sha256"] == SOURCE_SHA and receipt["bit_names"] == [source.variables[i].name for i in ids],
        "launch source or bits mismatch",
    )
    rows = receipt["masks"]
    require(len(rows) == 8 and {tuple(r["mask"]) for r in rows} == set(product((0, 1), repeat=3)), "missing masks")
    for row in rows:
        model = mask_model(base, symbols, terms, ids, row["mask"])
        require(row["model_sha256"] == sha256(snapshot(model)).hexdigest(), "mask model changed")
        require(row["status"] == "OPTIMAL" and row["incumbent"] == row["bound"], "incomplete mask certificate")
        require(row["bound"] == int(row["bound"]), "noninteger mask bound")
    zero_bound = next(int(r["bound"]) for r in rows if r["mask"] == [0, 0, 0])
    require(zero_bound == SOURCE_LAUNCH_MAX, "launch maximum differs from source-bound certificate")
    require(all(r["bound"] == zero_bound - sum(r["mask"]) for r in rows), "launch loss is not additive")
    maximum = max(int(r["bound"]) + sum(r["mask"]) for r in rows)
    original = cp_model_pb2.CpModelProto.FromString(raw)
    vector = [(clock, guard) for engine, clock, guard in tasks if engine == "cumul_valu"]
    mandatory = [clock for clock, guard in vector if guard is None]
    negative = [(clock, guard) for clock, guard in vector if guard is not None and guard < 0]
    positive = [(clock, guard) for clock, guard in vector if guard is not None and guard >= 0]
    require((len(mandatory), len(negative), len(positive)) == (64, 102, 23), "unexpected issue categories")
    require(
        len({g for _, g in negative}) == len(negative) and len({g for _, g in positive}) == len(positive),
        "duplicate vector presence",
    )
    require(all(bounds[x] >= 0 for x, _ in vector), "negative vector release")
    require(all(bounds[x] >= 4 for x, _ in positive), "optional vector can issue in startup")
    m = next(i for i, v in enumerate(original.variables) if v.name == "makespan")
    shifted = next(i for i, v in enumerate(original.variables) if v.name == "total_shifted_ops")
    require(original.variables[m].domain[0] >= 5, "startup and tail overlap")
    (resource,) = [c.cumulative for c in original.constraints if c.name == "cumul_valu"]
    require(not resource.capacity.vars and resource.capacity.offset == 6, "unexpected vector capacity")
    (row,) = [r for r in original.constraints if r.name == "total_shifted_ops_definition"]
    equality = Counter()
    for i, coefficient in zip(row.linear.vars, row.linear.coeffs, strict=True):
        equality[i] += coefficient
    expected = Counter(~guard for _, guard in negative)
    expected[shifted] -= 1
    require(
        not row.enforcement_literal and list(row.linear.domain) == [0, 0] and equality == expected,
        "shift identity changed",
    )
    upper, relative, _, _, conditional = relative_bounds(source, m)
    issues = [
        x for x in issues_with_consumer_deadlines(source, boolean, relative, conditional) if x.resource == "cumul_valu"
    ]
    require(Counter((x.start, x.guard) for x in issues) == Counter(vector), "vector issue mapping changed")
    require(all(x.deadline <= upper - 2 for x in issues), "vector drain deadline not proved")
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    rhs = len(mandatory) + len(negative) + 5 * resource.capacity.offset - maximum
    linear(
        candidate,
        "reduced_three_launch_vector_service",
        [(m, 6), (shifted, 1), *((g, -1) for _, g in positive), *((g, -1) for g in ids)],
        rhs,
        MAX,
    )
    require(
        candidate.objective == original.objective and candidate.solution_hint == original.solution_hint,
        "objective or hint changed",
    )
    require(
        list(candidate.variables) == list(original.variables)
        and list(candidate.constraints[:-1]) == list(original.constraints),
        "original model changed",
    )
    require(not replay(candidate, hint_values(original))["violations"], "original hint fails added row")
    return candidate, {
        "source_sha256": SOURCE_SHA,
        "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
        "prefix_max_plus_modes": maximum,
        "rhs": rhs,
        "core_before_shifts": len(mandatory) + len(negative),
        "positive_optional": len(positive),
        "vector_tail_latest": "M-2",
        "bit_names": receipt["bit_names"],
        "source_makespan_domain": list(original.variables[m].domain),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    require(ortools.__version__ == "9.15.6755", "unexpected OR-Tools version")
    args.out.mkdir(parents=True, exist_ok=False)
    raw = read_model(HERE.parent / "reduced-choice-clock/source.pb.gz")
    masks = launch(raw)
    candidate, audit = construct(raw, masks)
    result = {
        "masks": masks,
        "audit": audit,
        "optimization": compare_proof_effort(raw, candidate, deterministic_budget=2),
    }
    with (args.out / "receipt.json").open("x") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
