"""Certify native launch-priced service and replay its full-model root effect."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from conditional_launch import GLOBAL_SHA, SOURCE_SHA, digest, iff_at_least
from cpsat_lab import compare_models
from cpsat_lab._model import validate_budget
from endpoint import WEIGHT, objective_cap, read_model, require, tighten
from exact_terminal_shifts import audit
from global_service import geometry
from optimizer import MAX, linear
from prefix import CAPACITY, project, task_list
from prefix_idle import check_assignment
from priced_service import drain_frontier
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment
from scripts.research.solver_budget import budget_stop
from startup_choices import encoding_rows
from startup_compare import unique_variable
from terminal_lane_ancestry import audit_ancestry
from weighted_landmark import build_weighted

HERE = Path(__file__).resolve().parent
H, K, SHIFTS = 882, 3, 915
CASES = ((1, 4, 76), (2, 5, 100))
FIRST_ISSUE_SHA = "ffaf132f48d30fcbdb3fa6b5ef2458514ae6c204ffb1a0770dbf3c308b19fd9a"
FULL_COMPARATOR_SHA = "60ad54b7c3e4a4c7a478138af48b02d224cd77bd84df7258cbac190140d4f01e"


def archive(name):
    return json.loads(read_model(HERE / name))


def context(raw):
    require(sha256(raw).hexdigest() == SOURCE_SHA, "wrong native source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, shifts, optional, _, vectors = geometry(raw)
    tail_choices, scalars, sizes = audit(source, goal, shifts)
    owners, paths = audit_ancestry(source, goal, tail_choices)
    require(
        (scalars, vectors, len(owners), paths) == (3239, 6177, 32, 1024)
        and sizes == {"cumul_alu": 768, "cumul_valu": 96},
        "different compulsory work or terminal geometry",
    )
    require((CAPACITY["cumul_alu"], CAPACITY["cumul_valu"]) == (12, 6), "different arithmetic capacity")
    require(len(optional) == 323, "different optional-vector groups")
    certificates = {
        key: archive(name)
        for key, name in {
            "global": "global-service-certificate.json",
            "scalar": "scalar-service-receipt.json",
            "price": "priced-service-receipt.json",
            "first": "first-issue-receipt.json.gz",
            "load": "load-startup-root.json.gz",
        }.items()
    }
    launch = next(row for row in archive("conditional-launch-receipt.json") if "candidate_sha256" in row)
    require(
        all(row["source_sha256"] == SOURCE_SHA for row in (*certificates.values(), launch)),
        "prior certificates refer to a different source",
    )
    return source, goal, shifts, optional, certificates, launch


def build_projection(source, goal, minimum_launch, width):
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    c1 = unique_variable(model, "c1")
    boolean = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, boolean)
    require(len(model.variables[c1].domain) == 2 and model.variables[c1].domain[0] == 0, "unexpected launch domain")
    model.variables[c1].domain[0] = minimum_launch
    objective_cap(model, model.variables[goal].domain[-1])
    _, _, bounds, ordinary, guarded, _ = tighten(model)
    tasks = task_list(model)
    weight = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            weight[guard] += WEIGHT.get(engine, 0)
    symbols = {}
    projected = project(model, bounds, ordinary, guarded, tasks, width, {}, artifacts=symbols)
    encoding_rows(model, projected, symbols["guards"])
    vectors = sum(x for (i, _), x in symbols["issues"].items() if tasks[i][0] == "cumul_valu")
    scalars = sum(
        x
        for (i, _), x in symbols["issues"].items()
        if tasks[i][0] == "cumul_alu" and (tasks[i][2] is None or weight[tasks[i][2]] == weight[~tasks[i][2]])
    )
    projected.maximize(scalars + 4 * vectors)
    return projected, scalars, vectors


def measure_projection(source, goal, delay, width, maximum, budget):
    model, scalars, vectors = build_projection(source, goal, delay, width)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 180
    start = monotonic()
    status = solver.status_name(solver.solve(model))
    used = solver.response_proto.deterministic_time
    record = dict(
        minimum_launch=delay,
        width=width,
        status=status,
        deterministic_budget=budget,
        deterministic_time=used,
        stopped_on=budget_stop(status, used, budget, monotonic() - start, 180),
        bound=solver.best_objective_bound,
        proto_sha256=sha256(str(model.proto).encode()).hexdigest(),
    )
    print(json.dumps({"projection_probe": record}), flush=True)
    require(
        status == "OPTIMAL" and solver.best_objective_bound == maximum and solver.objective_value == maximum,
        "incomplete launch price certificate",
    )
    values = list(solver.response_proto.solution)
    check_assignment(model, values)
    record.update(
        scalars=solver.value(scalars),
        vectors=solver.value(vectors),
        assignment_sha256=sha256(bytes(values)).hexdigest(),
    )
    return record, bytes(values)


def model_copy(model):
    copied = cp_model_pb2.CpModelProto()
    copied.CopyFrom(model)
    return copied


def check_first_issue_model(model, receipt):
    require(
        digest(model) == FIRST_ISSUE_SHA == receipt["candidate_sha256"],
        "first-issue candidate digest mismatch",
    )


def comparator(raw, source, goal, shifts, optional, proofs, launch):
    hint = hint_values(source)
    c1 = unique_variable(source, "c1")
    optional = sorted(optional)
    baseline = model_copy(source)
    arithmetic = [(goal, 60), *((i, -8) for i in optional)]
    vectors = [(goal, 6), (shifts, 1), *((i, -1) for i in optional)]
    price = [(goal, 9), (shifts, -1), *((i, -1) for i in optional)]
    scalar_price = [(goal, 3), (shifts, -2)]
    global_proof = proofs["global"]
    require(
        (global_proof["arithmetic_rhs"], global_proof["vector_rhs"]) == (52877, 6197),
        "unexpected original global service constants",
    )
    linear(baseline, "relative_global_arithmetic_service", arithmetic, 52877, MAX)
    linear(baseline, "relative_global_vector_service", vectors, 6197, MAX)
    require(digest(baseline) == GLOBAL_SHA == global_proof["candidate_sha256"], "global service digest mismatch")

    launch_model = model_copy(baseline)
    launch_guards = [unique_variable(source, f"shift_{i}") for i in range(10, 15)]
    wide_guards = [
        unique_variable(source, f"shift_{i}") for i in (10, 11, 12, 13, 14, 876, 877, 878, 880, 884, 892, 7133)
    ]
    require(
        launch_guards == launch["shifts"]
        and wide_guards == launch["unrestricted_shifts"]
        and launch["delayed_rhs"] == 6198,
        "wrong launch receipt",
    )
    delayed = iff_at_least(launch_model, c1, 1, "conditional_launch_delayed", hint)
    linear(
        launch_model,
        "conditional_global_vector_service",
        [*vectors, *((i, -1) for i in launch_guards)],
        6197,
        MAX,
        delayed,
    )
    linear(launch_model, "conditional_global_five_tick_service", vectors, 6198, MAX, delayed)
    linear(
        launch_model,
        "unconditional_global_launch_shift_service",
        [*vectors, *((i, -1) for i in wide_guards)],
        6188,
        MAX,
    )
    require(digest(launch_model) == launch["candidate_sha256"], "conditional-launch digest mismatch")

    linear(baseline, "relative_scalar_vector_service", price, 7019, MAX)
    require(digest(baseline) == proofs["price"]["candidate_sha256"], "priced baseline digest mismatch")
    scalar_model = model_copy(source)
    scalar_model.constraints.extend(baseline.constraints[-3:-1])
    linear(scalar_model, "relative_scalar_service", scalar_price, 815, MAX)
    require(digest(scalar_model) == proofs["scalar"]["candidate_sha256"], "scalar-price digest mismatch")
    baseline.constraints.add().CopyFrom(scalar_model.constraints[-1])

    first = proofs["first"]
    require(digest(baseline) == first["baseline_sha256"], "first-issue baseline digest mismatch")
    bit = first["startup"]["source_bit"]
    require(bit == unique_variable(source, "shift_10"), "wrong source first-issue bit")
    coefficients = {tuple(row["price"]): row["coeffs_and_rhs"] for row in first["rows"]}
    for selected in first["selected_prices"]:
        rm, rs, rk, rb, rhs = coefficients[tuple(selected)]
        terms = [(goal, rm), (shifts, rs), (bit, rb), *((i, rk) for i in optional)]
        linear(baseline, f"first_issue_service_{selected[0]}_{selected[1]}", [(i, k) for i, k in terms if k], rhs, MAX)
    check_first_issue_model(baseline, first)

    load = proofs["load"]
    landmark, report = build_weighted(raw)
    require(
        report == load["weighted_landmark"] and report["lag"] == 879 and report["anchor_index"] == c1,
        "weighted LOAD proof mismatch",
    )
    bounds = [(r["minimum_load_tick"], r["minimum_k"], r["net_upper"], r["status"]) for r in load["startup"]]
    require(
        bounds == [(3, 0, 146, "OPTIMAL"), (2, 2, 139, "OPTIMAL"), (1, 4, 143, "OPTIMAL")]
        and global_proof["drain"]["required_arithmetic_lanes"]
        - global_proof["drain"]["three_clock_arithmetic_upper"]
        - 60 * (H - 8)
        == 151,
        "unexpected LOAD envelope certificate",
    )
    baseline.constraints.add().CopyFrom(landmark.constraints[-1])
    linear(baseline, "load_tick_and_optional_vectors", [(goal, 15), (c1, -2), *((i, -1) for i in optional)], 13225, MAX)

    native_count = len(source.constraints)
    baseline.variables.extend(launch_model.variables[len(source.variables) :])
    baseline.constraints.extend(launch_model.constraints[native_count + 2 :])
    baseline.solution_hint.CopyFrom(launch_model.solution_hint)
    donor = [*hint, int(hint[c1] >= 1)]
    require(digest(baseline) == FULL_COMPARATOR_SHA, "full comparator digest mismatch")
    verify_assignment(baseline, donor)
    return baseline, donor


def candidate_row(baseline, source, goal, shifts, optional, projection_proofs):
    c1 = unique_variable(source, "c1")
    lower = source.variables[goal].domain[0]
    require(lower >= max(width for _, width, _ in CASES) + 3, "launch and drain windows overlap")
    tail = max(a + 4 * v for v, a in drain_frontier().items())
    require(tail == 40, "wrong terminal price cap")
    guarded_rhs = [
        (27947 + 36 * (width + 3) - upper - tail + 3) // 4
        for (_, width, upper), proof in zip(CASES, projection_proofs, strict=True)
        if proof["status"] == "OPTIMAL" and proof["bound"] == upper
    ]
    require(guarded_rhs == [7021, 7024], "unverified launch bounds")
    # At H882, the previous LOAD envelope gives L <= 2. For M >= 883,
    # L <= M - 879 and the same price cases yield the stated affine inequality.
    candidate = model_copy(baseline)
    linear(
        candidate,
        "launch_priced_service",
        [(goal, 27), (shifts, -2), (c1, -5), *((i, -2) for i in sorted(optional))],
        21975,
        MAX,
    )
    return candidate


def root_arms(baseline, candidate, optional):
    arms = [model_copy(arm) for arm in (baseline, candidate)]
    for arm in arms:
        linear(arm, "query_optional_vector_count", [(i, 1) for i in sorted(optional)], K, K)
    return arms


def root_pair(baseline, candidate, optional, budget):
    result = compare_models(
        *root_arms(baseline, candidate, optional),
        upper={"makespan": H},
        fix={"total_shifted_ops": SHIFTS},
        project=["makespan", "c1", "total_shifted_ops"],
        stage="root",
        deterministic_budget=budget,
        retain_domains=True,
    )
    return dict(query=dict(makespan_at_most=H, optional=K, shifts=SHIFTS), report=result.report, domains=result.domains)


def replay(raw, source, goal, shifts, optional, proofs, launch):
    receipt = archive("joint-launch-drain-receipt.json")
    records = [r["projection_certificate"] for r in receipt if "projection_certificate" in r]
    for (delay, width, upper), record in zip(CASES, records, strict=True):
        require(
            (record["minimum_launch"], record["width"], record["bound"], record["status"])
            == (delay, width, upper, "OPTIMAL"),
            "unexpected projection receipt",
        )
        model, scalars, vectors = build_projection(source, goal, delay, width)
        values = read_model(HERE / f"joint-launch-l{delay}-w{width}.bin.gz")
        require(
            sha256(values).hexdigest() == record["assignment_sha256"]
            and sha256(str(model.proto).encode()).hexdigest() == record["proto_sha256"],
            "projection or archived witness digest mismatch",
        )
        check_assignment(model, list(values))
        for expr, key in ((scalars, "scalars"), (vectors, "vectors")):
            flat = cp_model.FlatIntExpr(expr)
            count = sum(values[v.index] * coef for v, coef in zip(flat.vars, flat.coeffs, strict=True)) + flat.offset
            require(count == record[key], "projected witness price differs")
        require(record["scalars"] + 4 * record["vectors"] == upper, "archived witness misses its price")
    baseline, donor = comparator(raw, source, goal, shifts, optional, proofs, launch)
    strengthened = candidate_row(baseline, source, goal, shifts, optional, records)
    verify_assignment(strengthened, donor)
    model_receipt = next(r for r in receipt if "comparator_sha256" in r)
    require(
        model_receipt["comparator_sha256"] == digest(baseline)
        and model_receipt["candidate_sha256"] == digest(strengthened),
        "full comparator or candidate digest mismatch",
    )
    root_receipt = next(r for r in receipt if "query" in r)
    require(root_receipt["query"] == dict(makespan_at_most=H, optional=K, shifts=SHIFTS), "unexpected full-model query")
    for arm, label in zip(root_arms(baseline, strengthened, optional), ("baseline", "candidate"), strict=True):
        require(digest(arm) == root_receipt["report"][label]["sha256"], "root-arm digest mismatch")
    print(json.dumps(dict(verified_projection_points=len(records), verified_donor_makespan=donor[goal])))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--root-budget", type=float, default=2)
    parser.add_argument("--witness-dir", type=Path)
    parser.add_argument("--replay-witnesses", action="store_true")
    args = parser.parse_args(argv)
    try:
        validate_budget(args.budget)
        validate_budget(args.root_budget)
    except ValueError as error:
        parser.error(str(error))
    raw = read_model(args.source)
    source, goal, shifts, optional, proofs, launch = context(raw)
    if args.replay_witnesses:
        replay(raw, source, goal, shifts, optional, proofs, launch)
        return
    projection_proofs = []
    for delay, width, upper in CASES:
        record, values = measure_projection(source, goal, delay, width, upper, args.budget)
        projection_proofs.append(record)
        if args.witness_dir:
            with (args.witness_dir / f"l{delay}-w{width}.bin").open("xb") as output:
                output.write(values)
        else:
            record["assignment_hex"] = values.hex()
        print(json.dumps({"projection_certificate": record}), flush=True)
    baseline, donor = comparator(raw, source, goal, shifts, optional, proofs, launch)
    candidate = candidate_row(baseline, source, goal, shifts, optional, projection_proofs)
    verify_assignment(candidate, donor)
    print(
        json.dumps(
            dict(
                source_sha256=SOURCE_SHA,
                comparator_sha256=digest(baseline),
                candidate_sha256=digest(candidate),
                verified_donor_makespan=donor[goal],
                added_variables=len(candidate.variables) - len(baseline.variables),
                added_constraints=len(candidate.constraints) - len(baseline.constraints),
            )
        ),
        flush=True,
    )
    print(json.dumps(root_pair(baseline, candidate, optional, args.root_budget)), flush=True)


if __name__ == "__main__":
    main()
