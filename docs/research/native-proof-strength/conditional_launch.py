"""Certify native conditional launch service and compare full-model root probes."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from cpsat_lab import compare_models
from cpsat_lab._model import validate_budget
from endpoint import read_model, require, tighten
from global_service import build as build_global
from optimizer import MAX, linear, new_var
from prefix import project, task_list
from scripts.research.cpsat_schedule_crossover import enabled, hint_values, in_domain, value_of, verify_assignment
from scripts.research.solver_budget import budget_stop
from startup_choices import encoding_rows
from startup_compare import unique_variable
from startup_clipped import clipped_projection

HERE = Path(__file__).resolve().parent
H = 882
SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
GLOBAL_SHA = "402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6"


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def projection(raw, width, delayed=True):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    c1 = unique_variable(source, "c1")
    domain = source.variables[c1].domain
    require(len(domain) == 2 and domain[0] == 0 and domain[-1] >= 1, "unexpected launch domain")
    if delayed:
        domain[0] = 1
    bits = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, bits)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    symbols = {}
    model = project(source, bounds, ordinary, guarded, tasks, width, {}, artifacts=symbols)
    encoding_rows(source, model, symbols["guards"])
    vectors = [(tick, event) for (i, tick), event in symbols["issues"].items() if tasks[i][0] == "cumul_valu"]
    model.clear_objective()
    return source, model, vectors, symbols


def certificate(raw, budget):
    rows, shift_ids, unrestricted_ids = [], None, None
    for width, delayed in ((4, True), (5, True), (4, False)):
        source, model, vectors, symbols = projection(raw, width, delayed)
        if width == 4:
            operations = (10, 11, 12, 13, 14) if delayed else (10, 11, 12, 13, 14, 876, 877, 878, 880, 884, 892, 7133)
            ids = [unique_variable(source, f"shift_{i}") for i in operations]
            require(all(i in symbols["guards"] for i in ids), "missing projected launch shift")
            if delayed:
                shift_ids = ids
            else:
                unrestricted_ids = ids
            model.add(
                sum(event for _, event in vectors) + sum(symbols["guards"][i] for i in ids) >= (15 if delayed else 24)
            )
        else:
            tasks = task_list(source)
            guards = {
                tasks[i][2]
                for i, _ in symbols["issues"]
                if tasks[i][0] == "cumul_valu" and tasks[i][2] is not None and tasks[i][2] >= 0
            }
            early_optional = sorted(source.variables[i].name for i in guards)
            require(
                early_optional == [f"cse_sub_active_{i}" for i in range(3)], "unexpected early optional vector census"
            )
            model.add(sum(event for tick, event in vectors if tick < 4) == 14)
            model.add(sum(event for tick, event in vectors if tick == 4) == 6)

        witness = cp_model.CpSolver()
        witness.parameters.num_workers = 1
        witness.parameters.random_seed = 0
        witness.parameters.linearization_level = 2
        witness.parameters.max_deterministic_time = budget
        witness.parameters.max_time_in_seconds = 180
        started = monotonic()
        status = witness.status_name(witness.solve(model))
        used = witness.response_proto.deterministic_time
        result = dict(
            width=width,
            delayed=delayed,
            status=status,
            deterministic_budget=budget,
            deterministic_time=used,
            stopped_on=budget_stop(status, used, budget, monotonic() - started, 180),
            variables=len(model.proto.variables),
            constraints=len(model.proto.constraints),
            branches=witness.num_branches,
            conflicts=witness.num_conflicts,
            proto_sha256=sha256(str(model.proto).encode()).hexdigest(),
        )
        if width == 5:
            result["early_optional_vectors"] = early_optional
        print(json.dumps({"projection": result}), flush=True)
        require(
            status == "INFEASIBLE" or (width == 5 and status == "UNKNOWN"), "incomplete or failed launch certificate"
        )
        rows.append(result)
    return shift_ids, unrestricted_ids, rows


def clipped_case(raw, floor, delayed):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    if delayed:
        source.variables[unique_variable(source, "c1")].domain[0] = 1
    bits = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, bits)
    artifacts = {}
    model, exact = clipped_projection(source, 5, floor, True, artifacts=artifacts)
    vectors = sum(
        event for (engine, _), events in artifacts["bins"].items() if engine == "cumul_valu" for event in events
    )
    model.add(vectors >= 20)
    return model, vectors, sum(artifacts["workload"]), len(exact)


def check_clipped_assignment(model, values):
    """Replay all clipped rows, including integer clocks and optional cumulatives."""
    proto = model.proto
    require(len(values) == len(proto.variables), "incomplete clipped assignment")
    require(
        all(in_domain(var.domain, value) for var, value in zip(proto.variables, values, strict=True)),
        "clipped variable domain violated",
    )
    active = [(i, row) for i, row in enumerate(proto.constraints) if enabled(row.enforcement_literal, values)]
    intervals = {}
    for i, row in active:
        if row.has_interval():
            iv = row.interval
            start, size, end = (value_of(expr, values) for expr in (iv.start, iv.size, iv.end))
            require(size == 1 and end == start + size, "invalid clipped issue interval")
            intervals[i] = start
    for _, row in active:
        if row.has_interval():
            continue
        if row.has_linear():
            linear_row = row.linear
            total = sum(k * values[i] for i, k in zip(linear_row.vars, linear_row.coeffs, strict=True))
            valid = in_domain(linear_row.domain, total)
        elif row.has_bool_or():
            valid = any(enabled([lit], values) for lit in row.bool_or.literals)
        elif row.has_bool_and():
            valid = enabled(row.bool_and.literals, values)
        elif row.has_exactly_one():
            valid = sum(enabled([lit], values) for lit in row.exactly_one.literals) == 1
        elif row.has_cumulative():
            cumulative = row.cumulative
            occupancy = Counter()
            for i, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
                if i in intervals:
                    occupancy[intervals[i]] += value_of(demand, values)
            valid = all(load <= value_of(cumulative.capacity, values) for load in occupancy.values())
        else:
            raise ValueError("unexpected clipped row")
        require(valid, "clipped assignment violates a projected row")


def replay_clipped_witness(raw, path, receipt):
    require(sha256(raw).hexdigest() == SOURCE_SHA, "wrong native source digest")
    proof = next(
        row["clipped_control"]
        for row in receipt
        if "clipped_control" in row and row["clipped_control"]["case"] == "free_saturated"
    )
    values = read_model(path)
    model, vectors, work, _ = clipped_case(raw, 151, False)
    require(sha256(str(model.proto).encode()).hexdigest() == proof["proto_sha256"], "unexpected clipped projection")
    require(sha256(values).hexdigest() == proof["assignment_sha256"], "unexpected clipped witness")
    check_clipped_assignment(model, list(values))
    for expression, key in ((vectors, "vectors"), (work, "work")):
        flat = cp_model.FlatIntExpr(expression)
        total = sum(values[i.index] * k for i, k in zip(flat.vars, flat.coeffs, strict=True)) + flat.offset
        require(total == proof[key], "clipped witness count differs")
    print(json.dumps(proof))


def clipped_controls(raw, floor, budget, witness_path):
    for case, delayed, minimum_work in (("delayed_saturated", True, 0), ("free_saturated", False, floor)):
        model, vectors, work, exact = clipped_case(raw, minimum_work, delayed)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = budget
        solver.parameters.max_time_in_seconds = 180
        started = monotonic()
        status = solver.status_name(solver.solve(model))
        used = solver.response_proto.deterministic_time
        result = dict(
            case=case,
            delayed=delayed,
            width=5,
            minimum_work=minimum_work,
            minimum_vectors=20,
            status=status,
            deterministic_budget=budget,
            deterministic_time=used,
            stopped_on=budget_stop(status, used, budget, monotonic() - started, 180),
            variables=len(model.proto.variables),
            constraints=len(model.proto.constraints),
            encoding_rows=exact,
            proto_sha256=sha256(str(model.proto).encode()).hexdigest(),
        )
        if not delayed and status in ("FEASIBLE", "OPTIMAL"):
            values = list(solver.response_proto.solution)
            check_clipped_assignment(model, values)
            result.update(
                vectors=solver.value(vectors),
                work=solver.value(work),
                assignment_sha256=sha256(bytes(values)).hexdigest(),
            )
            if witness_path:
                with witness_path.open("xb") as output:
                    output.write(bytes(values))
        print(json.dumps({"clipped_control": result}), flush=True)
        require(
            status == "INFEASIBLE" if delayed else status in ("OPTIMAL", "FEASIBLE"),
            "incomplete or failed clipped control",
        )


def iff_at_least(model, clock, cut, name, hint):
    flag = new_var(model, name, 0, 1, hint[clock] >= cut)
    linear(model, name + "_true", [(clock, 1)], cut, MAX, flag)
    linear(model, name + "_false", [(clock, 1)], -(1 << 63), cut - 1, ~flag)
    return flag


def experiment(raw, budget, witness_path=None):
    validate_budget(budget)
    require(sha256(raw).hexdigest() == SOURCE_SHA, "wrong native source digest")
    baseline, global_proof = build_global(raw, 2)
    require(
        digest(baseline) == GLOBAL_SHA == global_proof["candidate_sha256"],
        "global service comparator differs from verified archive",
    )
    goal = unique_variable(baseline, "makespan")
    c1 = unique_variable(baseline, "c1")
    shifts = unique_variable(baseline, "total_shifted_ops")
    vec_terms = list(zip(baseline.constraints[-1].linear.vars, baseline.constraints[-1].linear.coeffs, strict=True))
    require(
        vec_terms[:2] == [(goal, 6), (shifts, 1)] and len(vec_terms) == 325 and global_proof["vector_rhs"] == 6197,
        "wrong global vector geometry",
    )
    net_terms = vec_terms[1:]
    drain = global_proof["drain"]
    weighted_requirement = drain["required_arithmetic_lanes"] + 60 * 8 - drain["three_clock_arithmetic_upper"]
    floor = weighted_requirement - 60 * H
    require((weighted_requirement, floor) == (53071, 151), "wrong width-five source floor")
    shift_ids, unrestricted_ids, proofs = certificate(raw, budget)
    vector_prefix_cap = global_proof["vector_prefix"]["bound"]
    require(vector_prefix_cap == 14, "wrong unconditional W4 vector cap")
    vector_requirement = global_proof["vector_rhs"] + vector_prefix_cap + 6
    require(vector_requirement == 6217, "wrong width-five vector requirement")
    clipped_controls(raw, floor, max(4, budget), witness_path)
    delayed_rhs = vector_requirement - 19
    require(delayed_rhs == 6198 and delayed_rhs - 6 * H == 906, "unexpected delayed launch floor")

    hint = hint_values(baseline)
    verify_assignment(baseline, hint)
    candidate = cp_model_pb2.CpModelProto.FromString(baseline.SerializeToString())
    launched = iff_at_least(candidate, c1, 1, "conditional_launch_delayed", hint)
    linear(
        candidate, "conditional_global_vector_service", [*vec_terms, *((i, -1) for i in shift_ids)], 6197, MAX, launched
    )
    linear(candidate, "conditional_global_five_tick_service", vec_terms, delayed_rhs, MAX, launched)
    linear(
        candidate,
        "unconditional_global_launch_shift_service",
        [*vec_terms, *((i, -1) for i in unrestricted_ids)],
        6188,
        MAX,
    )
    augmented_hint = [*hint, int(hint[c1] >= 1)]
    verify_assignment(candidate, augmented_hint)
    print(
        json.dumps(
            dict(
                source_sha256=SOURCE_SHA,
                global_sha256=GLOBAL_SHA,
                candidate_sha256=digest(candidate),
                shifts=shift_ids,
                unrestricted_shifts=unrestricted_ids,
                floor=floor,
                delayed_rhs=delayed_rhs,
                donor=dict(
                    makespan=hint[goal],
                    c1=hint[c1],
                    shifts=hint[shifts],
                    optional=sum(hint[i] for i, _ in net_terms[1:]),
                    launch_shifts=sum(hint[i] for i in shift_ids),
                ),
                proofs=proofs,
            )
        ),
        flush=True,
    )

    for horizon, delay, net, vector_floor in (
        (None, False, None, 6197),
        (H, False, None, None),
        (H, False, 905, None),
        (H, True, 905, None),
    ):
        arms = [cp_model_pb2.CpModelProto.FromString(x.SerializeToString()) for x in (baseline, candidate)]
        for arm in arms:
            if vector_floor is not None:
                linear(arm, "query_vector_floor", vec_terms, vector_floor, vector_floor)
            if net is not None:
                linear(arm, "query_net_shift", net_terms, net, net)
            if delay:
                linear(arm, "query_launch_delayed", [(c1, 1)], 1, MAX)
        result = compare_models(
            *arms,
            upper={"makespan": horizon} if horizon is not None else {},
            project=["makespan", "c1", "total_shifted_ops"],
            stage="root",
            deterministic_budget=budget,
            retain_domains=True,
        )
        print(
            json.dumps(
                dict(
                    query=dict(horizon=horizon, net=net, delayed=delay, vector_floor=vector_floor),
                    comparison=result.report,
                    domains=result.domains,
                )
            ),
            flush=True,
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--write-clipped-witness", type=Path)
    parser.add_argument("--replay-clipped-witness", type=Path)
    args = parser.parse_args(argv)
    try:
        validate_budget(args.budget)
    except ValueError as error:
        parser.error(f"--budget: {error}")
    raw = read_model(args.source)
    if args.replay_clipped_witness:
        receipt = json.loads((HERE / "conditional-launch-receipt.json").read_text())
        replay_clipped_witness(raw, args.replay_clipped_witness, receipt)
    else:
        experiment(raw, args.budget, args.write_clipped_witness)


if __name__ == "__main__":
    main()
