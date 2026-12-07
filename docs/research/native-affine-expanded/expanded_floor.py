"""Certify a conservative all-mode floor on one expanded native CP-SAT export."""

import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path
from ortools.sat import cp_model_pb2
from cpsat_lab._model import snapshot
from endpoint import WEIGHT, WEIGHTED_CAPACITY, objective_cap, require, resource_issues, tighten
from choice_lags import add_choice_lags
from global_service import relative_bounds
from drain import drain_bound, store_paths
from optimizer import MAX, linear
from prefix import project, task_list
from startup_choices import encoding_rows
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment

ROOT = Path(__file__).resolve().parent
SOURCE = "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def verify_with_exactly_one(model, values):
    copy = cp_model_pb2.CpModelProto()
    copy.CopyFrom(model)
    count = 0
    for row in copy.constraints:
        if not row.HasField("exactly_one"):
            continue
        lits = list(row.exactly_one.literals)
        require(
            len(lits) == len(set(lits)) and all(list(copy.variables[max(i, ~i)].domain) == [0, 1] for i in lits),
            "unsupported exactly-one",
        )
        row.ClearField("exactly_one")
        offset = 0
        for lit in lits:
            row.linear.vars.append(lit if lit >= 0 else ~lit)
            row.linear.coeffs.append(1 if lit >= 0 else -1)
            offset += lit < 0
        row.linear.domain.extend([1 - offset, 1 - offset])
        count += 1
    require(count == 124, "unexpected exact-one groups")
    verify_assignment(copy, values)
    return count


def build(raw, launch, *, rerun_launch=False):
    require(digest(raw) == SOURCE, "source digest mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = source.objective.vars[0]
    require(
        source.variables[goal].name == "makespan"
        and list(source.objective.vars) == [goal]
        and list(source.objective.coeffs) == [1]
        and source.objective.scaling_factor == 1
        and source.objective.offset == 0
        and not source.objective.domain,
        "unexpected objective",
    )
    require(list(source.variables[goal].domain) == [878, 12153], "unexpected horizon")
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    p = cp_model_pb2.CpModelProto.FromString(raw)
    lag_counts = add_choice_lags(p, booleans)
    require(lag_counts == {"guarded": 128, "unconditional": 1280}, "choice lag structure changed")
    _, _, ab, _, _, ac = tighten(p)
    abs_issues = resource_issues(p, ab, ac)
    high, rb, ordinary, guarded, conditional = relative_bounds(p, goal)
    rel_issues = resource_issues(p, rb, conditional)
    require(
        len(abs_issues) == len(rel_issues)
        and all(
            (x.interval, x.resource, x.start, x.guard) == (y.interval, y.resource, y.start, y.guard)
            for x, y in zip(abs_issues, rel_issues)
        ),
        "absolute/relative issues differ",
    )
    ar = [x for x in abs_issues if x.resource in WEIGHT]
    charge = Counter()
    for x in ar:
        if x.guard is not None:
            charge[x.guard] += WEIGHT[x.resource]
    switches = {i for i in charge if i >= 0 and charge[i] > 0 and charge[i] == charge[~i]}
    core = [
        (x, y)
        for x, y in zip(abs_issues, rel_issues)
        if x.resource in WEIGHT and (x.guard is None or max(x.guard, ~x.guard) in switches)
    ]
    require(
        len(switches) == 3816 and len(core) == 39940 and len(ar) - len(core) == 456, "core/optional partition changed"
    )
    require(all(x.release >= 0 and y.deadline < high for x, y in core), "core issue can lie outside makespan")
    mass = sum(WEIGHT[x.resource] for x, _ in core if x.guard is None or x.guard >= 0)
    require(mass == 52637, "core workload changed")
    stores = [x for x in rel_issues if x.resource == "cumul_store"]
    late = [y for _, y in core if y.deadline >= high - 3]
    owners = store_paths(late, stores, ordinary, guarded, high)
    unowned = [x for x in late if not owners[x.interval]]
    require(
        len(unowned) == 2
        and all(x.guard is None for x in unowned)
        and {p.variables[x.start].name for x in unowned} == {"c2168", "c2169"},
        "unowned set changed",
    )
    credit = sum(WEIGHT[x.resource] for x in unowned)
    require(credit == 9, "unowned credit changed")
    excluded = {x.interval for x in unowned}
    for row in p.constraints:
        if row.name not in WEIGHT:
            continue
        pairs = [
            (i, d.SerializeToString())
            for i, d in zip(row.cumulative.intervals, row.cumulative.demands, strict=True)
            if i not in excluded
        ]
        del row.cumulative.intervals[:]
        del row.cumulative.demands[:]
        for i, data in pairs:
            row.cumulative.intervals.append(i)
            row.cumulative.demands.add().ParseFromString(data)
    drain = drain_bound(p, high, rb, ordinary, guarded, conditional)
    require(
        drain["required_arithmetic_lanes"] == mass - credit
        and drain["three_clock_arithmetic_upper"] == 64
        and drain["initial_drain_candidate_intervals"] == 864
        and not drain["conditional_exclusions"],
        "owned drain changed",
    )
    require(len(launch) == 3, "wrong startup receipt count")
    # Reconstruct exactly the three projected models used in the measured run.
    projection_source = cp_model_pb2.CpModelProto.FromString(raw)
    add_choice_lags(projection_source, booleans)
    objective_cap(projection_source, high)
    _, _, bounds, og, gg, _ = tighten(projection_source)
    tasks = task_list(projection_source)
    earlier = {}
    hashes = []
    for width, (row, upper) in enumerate(zip(launch, (8, 40, 74), strict=True), 1):
        require(
            row["source_sha256"] == SOURCE
            and row["horizon"] == high
            and row["width"] == width
            and row["status"] == "OPTIMAL"
            and row["upper"] == upper
            and row["feasible"] == upper
            and row["lag_counts"] == lag_counts,
            "startup receipt changed",
        )
        symbols = {}
        model = project(projection_source, bounds, og, gg, tasks, width, earlier, artifacts=symbols)
        counts = encoding_rows(projection_source, model, symbols["guards"])
        require(counts == row["constraint_counts"], "startup encoded row counts differ")
        hashes.append(digest(snapshot(model)))
        if rerun_launch:
            from ortools.sat.python import cp_model

            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.linearization_level = 2
            solver.parameters.max_deterministic_time = 2
            status = solver.solve(model)
            require(
                status == cp_model.OPTIMAL and solver.objective_value == upper and solver.best_objective_bound == upper,
                "launch solve differs",
            )
        earlier[width] = upper
    bound = mass + 6 * WEIGHTED_CAPACITY - launch[-1]["upper"] - (drain["three_clock_arithmetic_upper"] + credit)
    require(bound == 52850 and (bound + WEIGHTED_CAPACITY - 1) // WEIGHTED_CAPACITY == 881, "floor arithmetic changed")
    # These 456 optional intervals and 124 exactly-one rows are not charged by the
    # workload/launch relaxation; omitting them can only weaken this lower bound.
    types = Counter(c.WhichOneof("constraint") for c in source.constraints)
    require(types["exactly_one"] == 124, "alternative encoding changed")
    values = hint_values(source)
    require(values[goal] == 883, "expected the original 883 hint")
    exactly_one = verify_with_exactly_one(source, values)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(source)
    linear(candidate, "expanded_weighted_core_floor", [(goal, 60)], bound, MAX)
    verify_with_exactly_one(candidate, values)
    data = candidate.SerializeToString(deterministic=True)
    return data, {
        "source_sha256": SOURCE,
        "candidate_sha256": digest(data),
        "source_variables": len(source.variables),
        "source_constraints": len(source.constraints),
        "candidate_added_rows": 1,
        "source_exactly_one_rows": exactly_one,
        "ignored_unbalanced_arithmetic_intervals": len(ar) - len(core),
        "core_mass": mass,
        "balanced_shift_guards": len(switches),
        "core_interval_alternatives": len(core),
        "absolute_min_core_release": min(x.release for x, _ in core),
        "relative_min_core_tail": min(high - y.deadline for _, y in core),
        "unowned": [
            {"clock": p.variables[x.start].name, "interval": x.interval, "weight": WEIGHT[x.resource]} for x in unowned
        ],
        "unowned_credit": credit,
        "owned_drain": drain,
        "launch": launch,
        "launch_projection_sha256": hashes,
        "arithmetic_rhs": bound,
        "unconditional_makespan_floor": 881,
        "hint_makespan": 883,
        "hint_replayed": True,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="write the reconstructed candidate as gzip")
    parser.add_argument("--rerun-launch", action="store_true", help="re-solve the three small projections")
    args = parser.parse_args()
    raw = gzip.decompress((ROOT / "model.pb.gz").read_bytes())
    launch = json.loads((ROOT / "launch.json").read_bytes())
    candidate, report = build(raw, launch, rerun_launch=args.rerun_launch)
    require(json.loads(json.dumps(report)) == json.loads((ROOT / "proof.json").read_bytes()), "proof receipt mismatch")
    if args.export:
        with args.export.open("xb") as handle:
            handle.write(gzip.compress(candidate, mtime=0))
    print("Source-bound floor and original hint checked; M >= 881")
