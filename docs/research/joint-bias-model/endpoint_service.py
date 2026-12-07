"""Check signed, choice-aware endpoint service for the exact expanded bias graph."""

import argparse
from base64 import b64encode
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from endpoint import objective_cap, tighten
from cpsat_lab._model import load_model, snapshot
from joint_flow import active, hint_values, in_domain, replay
from prefix import CAPACITY, project, task_list
from service import boolean_projection, clause
from startup_choices import encoding_rows
from whole_service import actual_intervals, append, assert_witness, group_info, raw_minimum, solve, whole_rows

WEIGHT = {"cumul_alu": 1, "cumul_valu": 8, "cumul_flow": 4}
BUNDLE_CAPACITY = sum(CAPACITY[e] * k for e, k in WEIGHT.items())
SOURCE_SHA = "d18cb23640169f5bce454d630966a63b0b5c992f36ca86cb1d3f68ded8860713"


def all_choice_prices(source, witness):
    makespan, intervals, omitted = actual_intervals(source, witness, cover_consumers=True)
    if omitted or len(intervals) != 43_394:
        raise ValueError("source-relative proof did not cover all native issues")
    (pooled,) = (r for r in whole_rows(source, makespan, intervals) if r[0] == "1alu+8valu+4flow")
    return pooled, intervals


def check_boolean_rows(source, values):
    for row in source.constraints:
        kind = row.WhichOneof("constraint")
        if kind == "linear" and set(row.linear.vars) <= values.keys():
            if active(row.enforcement_literal, values):
                actual = sum(k * values[i] for i, k in zip(row.linear.vars, row.linear.coeffs, strict=True))
                if not in_domain(actual, row.linear.domain):
                    raise ValueError(f"Boolean witness violates {row.name}")
        elif kind in ("bool_or", "bool_and", "exactly_one", "at_most_one") and active(row.enforcement_literal, values):
            literals = getattr(row, kind).literals
            count = sum(active([literal], values) for literal in literals)
            valid = {
                "bool_or": count > 0,
                "bool_and": count == len(literals),
                "exactly_one": count == 1,
                "at_most_one": count <= 1,
            }
            if not valid[kind]:
                raise ValueError(f"Boolean witness violates {row.name}")


def aggregate_ports(source, intervals, horizon, budget):
    projection, coordinates, literal = boolean_projection(source)
    charges = defaultdict(Counter)
    for engine, _, guard, _, _ in intervals:
        charges[engine][guard] += 1
    if CAPACITY.keys() != charges.keys():
        raise ValueError("expected all five native ports")
    capacity = {engine: ports * horizon for engine, ports in CAPACITY.items()}
    for engine, costs in charges.items():
        projection.add(sum(fee if g is None else fee * literal(g) for g, fee in costs.items()) <= capacity[engine])
    status, assignment = solve(projection, budget)
    if assignment is None:
        raise ValueError(f"aggregate witness was not found: {status}")
    values = {i: assignment[v.index] for i, v in coordinates.items()}
    check_boolean_rows(source, values)
    usage = {
        engine: sum(fee for g, fee in costs.items() if g is None or active([g], values))
        for engine, costs in charges.items()
    }
    if any(usage[engine] > cap for engine, cap in capacity.items()):
        raise ValueError("aggregate witness exceeded port capacity")
    witness_text = json.dumps(dict(sorted(values.items())), separators=(",", ":")) + "\n"
    status.pop("cycles", None)
    status.pop("bound", None)
    return {
        "horizon": horizon,
        "solver": status,
        "capacity": capacity,
        "usage": usage,
        "weighted_work": sum(WEIGHT.get(engine, 0) * count for engine, count in usage.items()),
        "witness_coordinates": len(values),
        "witness_sha256": sha256(witness_text.encode()).hexdigest(),
        "selected_arms": [next(j for j, g in enumerate(group) if values[g]) for group in group_info(source)],
    }


def native_control(source, hint, floor, budget, output):
    makespan, intervals, _ = actual_intervals(source, hint)
    if floor > hint[makespan]:
        raise ValueError("endpoint floor rejects the checked source incumbent")
    model = load_model(source)
    var = model.get_int_var_from_proto_index
    append(model, whole_rows(source, makespan, intervals), makespan, hint, var)
    model.add(var(makespan) >= floor)
    if validation := model.validate():
        raise ValueError(validation)
    status, assignment = solve(model, budget)
    if assignment is None:
        raise ValueError(f"native solve lost the checked source witness: {status}")
    assert_witness(source, assignment)
    if assignment[makespan] < floor:
        raise ValueError("native solve returned an assignment outside the checked floor")
    text = json.dumps(assignment) + "\n"
    output.write_text(text)
    status["assignment_sha256"] = sha256(text.encode()).hexdigest()
    return status


def packed_bits(witness):
    packed = bytearray((len(witness) + 7) // 8)
    for i, value in enumerate(witness):
        if value not in (0, 1):
            raise ValueError("endpoint model has non-Boolean coordinates")
        packed[i // 8] |= value << (i % 8)
    return b64encode(packed).decode("ascii")


def use_native_booleans(source, projected, guards):
    """Reuse the original Boolean variable IDs across clocks and issue modes."""
    encoding_rows(source, projected, guards)

    def literal(g):
        index = max(g, ~g)
        if index not in guards:
            var = source.variables[index]
            if list(var.domain) != [0, 1]:
                raise ValueError("unexpected non-Boolean guard")
            guards[index] = projected.new_bool_var(var.name)
        return guards[index] if g >= 0 else ~guards[index]

    for row in source.constraints:
        for kind in ("bool_and", "exactly_one", "at_most_one"):
            if not row.HasField(kind):
                continue
            flags = [literal(g) for g in getattr(row, kind).literals]
            if not row.enforcement_literal:
                getattr(projected, f"add_{kind}")(flags)
            else:
                guards_off = [~literal(g) for g in row.enforcement_literal]
                if kind == "bool_and":
                    for flag in flags:
                        clause(projected, [*guards_off, flag])
                else:
                    if kind == "exactly_one":
                        clause(projected, [*guards_off, *flags])
                    for i, flag in enumerate(flags):
                        for other in flags[i + 1 :]:
                            clause(projected, [*guards_off, ~flag, ~other])


def reversed_calendar(horizon, bounds, ordinary, conditional):
    """Coordinate transform y = horizon - 1 - x for each original start."""
    n = len(bounds) // 2
    rebased = [b + horizon - 1 for b in bounds[n:]] + [b + 1 - horizon for b in bounds[:n]]
    reverse_ordinary = {x - n: {(y - n, lag) for y, lag in terms if y >= n} for x, terms in ordinary.items() if x >= n}
    reverse_conditional = {
        x - n: {g: {(y - n, lag) for y, lag in terms if y >= n} for g, terms in arms.items()}
        for x, arms in conditional.items()
        if x >= n
    }
    return rebased, reverse_ordinary, reverse_conditional


def single_endpoint(source, domains, tasks, width, budget, cutoff_check):
    bounds, ordinary, conditional = domains
    metadata = {}
    relaxation = project(source, bounds, ordinary, conditional, tasks, width, {}, artifacts=metadata)
    use_native_booleans(source, relaxation, metadata["guards"])
    issue = metadata["issues"]
    if any(tick < 0 or tick >= width for _, tick in issue):
        raise ValueError("projected issue is outside the charged window")
    work = sum(WEIGHT.get(tasks[i][0], 0) * v for (i, _), v in issue.items())
    relaxation.maximize(work)
    if validation := relaxation.validate():
        raise ValueError(validation)
    ans, witness = solve(relaxation, budget)
    if ans["status"] not in ("FEASIBLE", "OPTIMAL", "UNKNOWN"):
        raise ValueError(f"unusable endpoint solve result: {ans}")
    out = {
        "projected_variables": len(relaxation.proto.variables),
        "projected_rows": len(relaxation.proto.constraints),
        "eligible": dict(Counter(tasks[i][0] for i, _ in issue)),
        "width": width,
    }
    if witness is None:
        if cutoff_check:
            raise ValueError(f"required endpoint upper bound was not reported: {ans}")
        ans.pop("bound", None)
        out["weighted_usage_upper"] = width * BUNDLE_CAPACITY
        out["upper_scope"] = "port-capacity-only"
    else:
        data = snapshot(relaxation)
        checked = replay(cp_model_pb2.CpModelProto.FromString(data), witness)
        if checked["violations"]:
            raise ValueError(f"invalid endpoint witness: {checked}")
        out["projection_model_sha256"] = sha256(data).hexdigest()
        out["projection_witness_bits"] = packed_bits(witness)
        out["chosen_per_engine"] = dict(Counter(tasks[i][0] for (i, _), v in issue.items() if witness[v.index]))
        upper = int(ans["bound"])
        if upper != ans["bound"] or not 0 <= upper <= width * BUNDLE_CAPACITY:
            raise ValueError(f"unexpected endpoint maximum bound: {ans['bound']}")
        actual = sum(WEIGHT.get(engine, 0) * count for engine, count in out["chosen_per_engine"].items())
        if actual != ans["cycles"] or actual > upper:
            raise ValueError("projection witness work differs from the solver objective")
        out["weighted_usage_upper"] = upper
        if cutoff_check:
            relaxation.add(work >= out["weighted_usage_upper"] + 1)
            relaxation.clear_objective()
            checked, _ = solve(relaxation, budget)
            if checked["status"] != "INFEASIBLE":
                raise ValueError(f"endpoint cutoff not refuted: {checked}")
            checked.pop("bound", None)
            out["one_unit_above_infeasible"] = checked
    out["unavailable_weighted_service"] = width * BUNDLE_CAPACITY - out["weighted_usage_upper"]
    if "cycles" in ans:
        ans["maximum_weighted_work_found"] = ans.pop("cycles")
    return out | ans


def diagnose(source, horizon, head_width, tail_width, budget, cutoff_check):
    objective_cap(source, horizon)
    bits = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    extra_edges = add_choice_lags(source, bits)
    _, _, domains, ordinary, conditional, _ = tighten(source)
    tasks = task_list(source)
    head = single_endpoint(source, (domains, ordinary, conditional), tasks, head_width, budget, cutoff_check)
    reversed_domains = reversed_calendar(horizon, domains, ordinary, conditional)
    tail = single_endpoint(source, reversed_domains, tasks, tail_width, budget, cutoff_check)
    return {
        "horizon_at_most": horizon,
        "source_derived_additional_choice_lag_rows": extra_edges,
        "native_unit_intervals": len(tasks),
        "endpoints": {"head": head, "tail": tail},
        "total_service_upper": BUNDLE_CAPACITY * (horizon - head_width - tail_width)
        + head["weighted_usage_upper"]
        + tail["weighted_usage_upper"],
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("model", type=Path)
    cli.add_argument("receipt", type=Path)
    cli.add_argument("--budget", type=float, default=0.25)
    cli.add_argument("--horizon", type=int, default=876)
    cli.add_argument("--head-width", type=int, default=2)
    cli.add_argument("--tail-width", type=int, default=1)
    cli.add_argument("--skip-cutoff-check", action="store_true")
    cli.add_argument("--aggregate-ports", action="store_true")
    native = cli.add_mutually_exclusive_group()
    native.add_argument("--native-budget", type=float)
    native.add_argument("--total-budget", type=float, help="charge the cutoff solves against a shared budget")
    cli.add_argument("--native-assignment", type=Path)
    args = cli.parse_args()
    if not __debug__:
        cli.error("endpoint verification requires Python assertions")
    if min(args.head_width, args.tail_width) < 1 or args.head_width + args.tail_width > args.horizon:
        cli.error("expected positive, disjoint windows")
    if not isfinite(args.budget) or args.budget <= 0:
        cli.error("expected a positive finite deterministic budget")
    native_budget = args.native_budget if args.native_budget is not None else args.total_budget
    if native_budget is not None and (not isfinite(native_budget) or native_budget <= 0):
        cli.error("expected a positive finite native or total deterministic budget")
    if (native_budget is None) != (args.native_assignment is None):
        cli.error("--native-assignment must be given with a native or total budget")
    raw = args.model.read_bytes()
    if sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("expected the exact expanded bias source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(source)
    assert_witness(source, hint)
    pooled, intervals = all_choice_prices(source, hint)
    work = raw_minimum(source, pooled, (), args.budget)
    diag = diagnose(
        cp_model_pb2.CpModelProto.FromString(raw),
        args.horizon,
        args.head_width,
        args.tail_width,
        args.budget,
        not args.skip_cutoff_check,
    )
    report = {
        "source_model_sha256": SOURCE_SHA,
        "weighted_bundle_capacity": BUNDLE_CAPACITY,
        "weights": WEIGHT,
        "all_choice_raw_work": work,
    } | diag
    if not args.skip_cutoff_check and work["min_weighted_work"] > diag["total_service_upper"]:
        report["makespan_lower_bound"] = args.horizon + 1
    if args.aggregate_ports:
        report["aggregate_ports"] = aggregate_ports(source, intervals, args.horizon, args.budget)
    if native_budget is not None:
        if "makespan_lower_bound" not in report:
            raise ValueError("the native comparison requires a freshly verified endpoint floor")
        proof_dt = (
            work["dt"]
            + work["minimum_minus_1_feasibility"]["dt"]
            + sum(e["dt"] + e["one_unit_above_infeasible"]["dt"] for e in diag["endpoints"].values())
        )
        search_budget = native_budget - proof_dt if args.total_budget is not None else native_budget
        if search_budget <= 0:
            raise ValueError("no deterministic budget left after the cutoff solves")
        report["native_control"] = native_control(
            source, hint, report["makespan_lower_bound"], search_budget, args.native_assignment
        )
        report["native_control"]["proof_dt"] = proof_dt
        report["native_control"]["total_dt"] = report["native_control"]["dt"] + proof_dt
    args.receipt.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
