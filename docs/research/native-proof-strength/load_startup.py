"""Connect native mandatory LOAD timing to the number of optional vector starts."""

import argparse
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_groups import choice_groups
from choice_lags import add_choice_lags
from endpoint import objective_cap, read_model, require, tighten
from global_service import geometry
from optimizer import linear, MAX
from prefix import project, task_list
from prefix_idle import check_assignment
from startup_choices import encoding_rows
from startup_compare import unique_variable
from weighted_landmark import build_weighted

HERE = Path(__file__).parent
FAN_DIGEST = "5f118e65246f7405f47618bed311796c9154f410cce3bffe12f03ee7cd30a710"


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def startup_projection(proof, anchor, optional, delay, minimum, *, artifacts=None):
    source = cp_model_pb2.CpModelProto()
    source.CopyFrom(proof)
    require(list(source.variables[anchor].domain)[0] == 0, "unexpected LOAD release")
    source.variables[anchor].domain[0] = delay
    objective_cap(source, 882)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    symbols = {} if artifacts is None else artifacts
    # The threshold projection needs no earlier experimental service ceilings.
    model = project(source, bounds, ordinary, guarded, tasks, 5, {}, artifacts=symbols)
    encoding_rows(source, model, symbols["guards"])
    core = sum(t for terms in symbols["work"].values() for t in terms)
    total = sum(symbols["guards"][bit] for bit in sorted(optional))
    early = [
        x for (task, _), x in symbols["issues"].items() if tasks[task][0] == "cumul_valu" and tasks[task][2] in optional
    ]
    model.add_linear_constraint(total, minimum, 5)
    # Net service subtracts a selected extra vector only if it does not issue
    # in the first five ticks. Every selected vector is excluded from the drain.
    model.maximize(core + 8 * sum(early) - 8 * total)
    if artifacts is not None:
        artifacts.update(tasks=tasks, clock_bounds=bounds, clock_count=len(source.variables))
    return model, core, total, early


def conditional_bound(proof, anchor, optional, delay, minimum, budget):
    model, core, total, early = startup_projection(proof, anchor, optional, delay, minimum)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    require(status == cp_model.OPTIMAL, f"incomplete startup proof at delay {delay}, K≥{minimum}")
    values = list(solver.response_proto.solution)
    check_assignment(model, values)
    score = solver.value(core) + 8 * sum(solver.value(v) for v in early) - 8 * solver.value(total)
    require(score == solver.best_objective_bound == solver.objective_value, "inconsistent endpoint proof")
    return dict(
        minimum_k=minimum,
        minimum_load_tick=delay,
        net_upper=score,
        compulsory=solver.value(core),
        optional=solver.value(total),
        early_optional=sum(solver.value(v) for v in early),
        deterministic_time=solver.response_proto.deterministic_time,
        status=solver.status_name(status),
        assignment_hex=bytes(values).hex(),
    )


def build(raw, load_parent, budget):
    cert = json.loads((HERE / "global-service-certificate.json").read_bytes())
    require(sha256(raw).hexdigest() == cert["source_sha256"], "unexpected source")
    require(sha256(load_parent).hexdigest() == FAN_DIGEST, "unexpected four-LOAD-row comparison model")
    weighted, fan = build_weighted(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    anchor = fan["anchor_index"]
    goal, shifts, option_map, drain, _ = geometry(raw)
    bits = sorted(option_map)
    require(fan["lag"] == 879 and cert["arithmetic_rhs"] == 52877 and cert["vector_rhs"] == 6197, "bound inputs differ")
    require(
        drain["required_arithmetic_lanes"] == 52655 and drain["three_clock_arithmetic_upper"] == 64,
        "unexpected endpoint service",
    )
    require(
        len(bits) == 323 and all(dist >= 4 for _, dist in option_map.values()), "optional vector can issue in drain"
    )
    linear(model, "relative_global_arithmetic_service", [(goal, 60), *((i, -8) for i in bits)], 52877, MAX)
    linear(model, "relative_global_vector_service", [(goal, 6), (shifts, 1), *((i, -1) for i in bits)], 6197, MAX)
    require(digest(model) == cert["candidate_sha256"], "global two-row control mismatch")
    prior = cp_model_pb2.CpModelProto.FromString(load_parent)
    fan_rows = [row for row in prior.constraints if row.name.startswith("mandatory_load_fan_deadline_")]
    require(len(fan_rows) == 4, "unexpected LOAD comparison rows")
    for row in fan_rows:
        model.constraints.add().CopyFrom(row)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(model)
    (weighted_row,) = [row for row in weighted.constraints if row.name == "weighted_arithmetic_landmark"]
    candidate.constraints.add().CopyFrom(weighted_row)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    add_choice_lags(source, {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]})
    measurements = [conditional_bound(source, anchor, set(bits), d, k, budget) for d, k in ((3, 0), (2, 2), (1, 4))]
    required = drain["required_arithmetic_lanes"] - 60 * (882 - 5 - 3) - drain["three_clock_arithmetic_upper"]
    require(
        required == 151 and all(r["net_upper"] < required for r in measurements),
        "startup proof does not imply the 882 envelope",
    )
    linear(
        candidate, "load_tick_and_optional_vectors", [(goal, 15), (anchor, -2), *((i, -1) for i in bits)], 13225, MAX
    )
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    require(15 * hint[goal] - 2 * hint[anchor] - sum(hint[i] for i in bits) >= 13225, "new row excludes original hint")
    report = dict(
        ortools_version=ortools.__version__,
        required_net_service=required,
        source_sha256=cert["source_sha256"],
        load_parent_sha256=FAN_DIGEST,
        baseline_sha256=digest(model),
        candidate_sha256=digest(candidate),
        deterministic_budget_per_projection=budget,
        weighted_landmark=fan,
        startup=measurements,
    )
    groups = choice_groups(source, {i: 8 for i in bits})
    owner, members = next((o, sorted(m)) for o, m in sorted(groups.items()) if len(m) >= 3)
    return model, candidate, report, [source.variables[i].name for i in (owner, *members[:3])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "load_parent", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--startup-budget", type=float, default=4)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--root", type=float)
    mode.add_argument("--optimize", type=float)
    mode.add_argument("--export", action="store_true")
    args = parser.parse_args()
    require(
        all(math.isfinite(b) and b > 0 for b in (args.startup_budget, args.root, args.optimize) if b is not None),
        "expected a positive deterministic budget",
    )
    left, right, report, four = build(read_model(args.source), read_model(args.load_parent), args.startup_budget)
    if args.export:
        with args.output.open("xb") as f:
            f.write(right.SerializeToString(deterministic=True))
        return
    if args.root:
        from cpsat_lab import compare_models

        report["root"] = []
        for choices in ([], four):
            probe = compare_models(
                left,
                right,
                stage="root",
                project="c1",
                fix={"makespan": 882, **{k: 1 for k in choices}},
                retain_domains=True,
                deterministic_budget=args.root,
            )
            report["root"].append(probe.report | {"domains": probe.domains})
    if args.optimize:
        from cpsat_lab import compare_proof_effort

        report["original_optimization"] = compare_proof_effort(left, right, deterministic_budget=args.optimize)
    opener = gzip.open if args.output.suffix == ".gz" else open
    with opener(args.output, "xt") as f:
        json.dump(report, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
