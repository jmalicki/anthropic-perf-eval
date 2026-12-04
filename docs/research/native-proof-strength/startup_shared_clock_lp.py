"""Check shared-clock mode conservation in native five-tick LPs and CP-SAT probes."""

import argparse
from collections import defaultdict
from fractions import Fraction
import gzip
from hashlib import sha256
import json
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from cpsat_lab import build_boolean_lp, check_boolean_lp_point, diagnose_boolean_lp
from cpsat_lab._model import snapshot
from scripts.research.solver_budget import budget_stop
from startup_static_lp import (
    HERE,
    NATIVE_SOURCE_SHA,
    PROJECTION_SHA,
    WEIGHTED_CAPACITY,
    WIDTH,
    add_choice_lags,
    channels,
    geometry,
    read_model,
    replay_certificate,
    require,
    startup_projection,
    strengthen,
    unique_variable,
    value,
)

CASES = ((3, 0), (2, 2), (1, 4))
WALL_BACKSTOP_SECONDS = 300


def ref(literal):
    return literal if type(literal) is bool else (literal.index,)


def shared_clock_rows(original, model, symbols, groups):
    """Conserve clock-date mass across mutually exclusive source resource arms."""
    tasks = defaultdict(list)
    for task, (_, clock, _) in enumerate(symbols["tasks"]):
        tasks[clock].append(task)
    exact_one = {}
    for index, row in enumerate(original.constraints):
        if (
            row.HasField("linear")
            and not row.enforcement_literal
            and list(row.linear.domain) == [1, 1]
            and all(weight == 1 for weight in row.linear.coeffs)
        ):
            exact_one[frozenset(row.linear.vars)] = index
    projected_one_hot = {
        frozenset(row.linear.vars)
        for row in model.proto.constraints
        if row.has_linear()
        and not row.enforcement_literal
        and list(row.linear.domain) == [1, 1]
        and all(weight == 1 for weight in row.linear.coeffs)
    }
    audit, equalities = [], []
    for clock, family in tasks.items():
        if len(family) <= 1 or not any(task in groups for task in family):
            continue
        require(all(task in groups for task in family), "shared clock has a missing arm")
        guards = [symbols["tasks"][task][2] for task in family]
        require(all(literal is not None for literal in guards), "unexpected shared-clock mandatory issue")
        if len(guards) == 2 and guards[0] == ~guards[1]:
            one_hot_row = None
        else:
            require(
                len(set(guards)) == len(guards) and min(guards) >= 0 and frozenset(guards) in exact_one,
                "shared clock lacks an original one-hot mode row",
            )
            require(
                frozenset(symbols["guards"][guard].index for guard in guards) in projected_one_hot,
                "shared clock lacks the projected copy of its one-hot mode row",
            )
            one_hot_row = exact_one[frozenset(guards)]
        dates = []
        arms = [groups[task] for task in family]
        for slots in zip(*arms, strict=True):
            tick, _, _, after, before, _ = slots[0]
            require(
                all((row[0], ref(row[3]), ref(row[4])) == (tick, ref(after), ref(before)) for row in slots),
                "shared modes disagree on projected clock dates",
            )
            issues = [row[2] for row in slots]
            model.add(sum(issues) == after - before)
            equalities.append((issues, after, before))
            dates.append(tick)
        audit.append(
            {
                "source_clock": original.variables[clock].name,
                "source_clock_index": clock,
                "source_arms": guards,
                "source_one_hot_row": one_hot_row,
                "dates": dates,
            }
        )
    return audit, equalities


def source_context(raw):
    digest = sha256(raw).hexdigest()
    archive = json.loads(gzip.decompress((HERE / "load-startup-root.json.gz").read_bytes()))
    require(digest == NATIVE_SOURCE_SHA == archive["source_sha256"], "unexpected native source digest")
    _, _, optional, drain, _ = geometry(raw)
    tail_start, tail_end = drain["interval"]
    require(tail_end - tail_start == 3, "unexpected native drain interval")
    middle_ticks = 882 - WIDTH - (tail_end - tail_start)
    required = (
        drain["required_arithmetic_lanes"] - WEIGHTED_CAPACITY * middle_ticks - drain["three_clock_arithmetic_upper"]
    )
    require(required == 151, "unexpected native service requirement")
    return set(optional), required, archive["startup"]


def cases(raw, branches, context):
    optional, _, archives = context
    source = cp_model_pb2.CpModelProto.FromString(raw)
    anchor = unique_variable(source, "c1")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    add_choice_lags(source, {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]})
    by_case = {(row["minimum_load_tick"], row["minimum_k"]): row for row in archives}
    for delay, optional_minimum in branches:
        symbols = {}
        base, _, _, _ = startup_projection(source, anchor, optional, delay, optional_minimum, artifacts=symbols)
        if (delay, optional_minimum) == CASES[0]:
            require(sha256(snapshot(base)).hexdigest() == PROJECTION_SHA, "primary projection changed")
        issue_groups = channels(base, symbols)
        local = base.clone()
        added = strengthen(local, issue_groups, "joint")
        shared = local.clone()
        audit, equalities = shared_clock_rows(original, shared, symbols, issue_groups)
        require(
            len(shared.proto.variables) == len(local.proto.variables)
            and len(shared.proto.constraints) - len(local.proto.constraints) == len(equalities) == 165,
            "unexpected shared-clock projection geometry",
        )
        witness = by_case[delay, optional_minimum]
        require(witness["status"] == "OPTIMAL", "missing archived integer reference")
        expected = witness["net_upper"]
        values = bytes.fromhex(witness["assignment_hex"])
        require(
            all(check_boolean_lp_point(build_boolean_lp(model), values) == expected for model in (base, local, shared)),
            "equivalent channels rejected archived integer witness",
        )
        yield (delay, optional_minimum), base, local, shared, added, audit, equalities, expected


def case_metadata(branch, added, audit, expected):
    return {
        "minimum_load_tick": branch[0],
        "minimum_optional_choices": branch[1],
        "archived_integer_maximum": expected,
        "local_rows": added,
        "shared_clock_families": audit,
        "shared_clock_rows": sum(len(row["dates"]) for row in audit),
    }


def discrepancies(arm, equalities):
    point = tuple(Fraction(x) for x in arm["point"])
    residual = [
        sum(value(issue, point) for issue in issues) - value(after, point) + value(before, point)
        for issues, after, before in equalities
    ]
    return {"violated_equalities": sum(r != 0 for r in residual), "sum_absolute_residual": str(sum(map(abs, residual)))}


def static_report(raw, budget, replay=None):
    context = source_context(raw)
    earlier = json.loads(gzip.decompress((HERE / "startup-static-lp.json.gz").read_bytes()))
    prefix = {
        "native_source_sha256": sha256(raw).hexdigest(),
        "ortools_version": ortools.__version__,
        "native_net_requirement": context[1],
    }
    if replay is not None:
        require(all(replay[k] == v for k, v in prefix.items()), "receipt source or threshold changed")
        require(len(replay["cases"]) == len(CASES), "receipt branch count differs")
    rows = []
    for idx, (branch, _, local, shared, added, audit, equalities, expected) in enumerate(cases(raw, CASES, context)):
        data = case_metadata(branch, added, audit, expected)
        if replay is not None:
            prior = replay["cases"][idx]
            require(all(prior[k] == v for k, v in data.items()), "receipt model metadata differs")

        results = {}
        for name, model in (("local", local), ("shared_clock", shared)):
            if replay is not None:
                result = prior["lp"][name]
            elif branch == CASES[0] and name == "local":
                result = earlier["arms"]["joint"]["lp"]
            else:
                result = diagnose_boolean_lp(model, deterministic_budget=budget, iteration_limit=20_000)
            score = replay_certificate(build_boolean_lp(model), result)
            if name == "shared_clock":
                require(
                    score < prefix["native_net_requirement"], "shared-clock optimized LP reaches the native threshold"
                )
            results[name] = result
            print(*branch, name, score, result["iterations"], flush=True)
        diff = discrepancies(results["local"], equalities)
        if replay is not None:
            require(diff == prior["local_point_discrepancies"], "receipt discrepancies differ")
        rows.append(data | {"lp": results, "local_point_discrepancies": diff})
    return prefix | {"cases": rows}


def run_decision(model, threshold, stop_at_root, budget):
    lp = build_boolean_lp(model)
    model.add(sum(a * model.get_bool_var_from_proto_index(i) for i, a in lp.objective) + lp.offset >= threshold)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.stop_after_root_propagation = stop_at_root
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = WALL_BACKSTOP_SECONDS
    status = solver.solve(model)
    r = solver.response_proto
    name = solver.status_name(status)
    require(status != cp_model.MODEL_INVALID, r.solution_info)
    return {
        "model_sha256": sha256(snapshot(model)).hexdigest(),
        "threshold": threshold,
        "status": name,
        "root_only": stop_at_root,
        "parameters": str(solver.parameters),
        "deterministic_time": r.deterministic_time,
        "stop": budget_stop(name, r.deterministic_time, budget, r.wall_time, WALL_BACKSTOP_SECONDS),
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "lp_iterations": r.num_lp_iterations,
        "binary_propagations": r.num_binary_propagations,
        "integer_propagations": r.num_integer_propagations,
    }


def decisions(raw, budget):
    context = source_context(raw)
    threshold = context[1]
    ((branch, base, _, shared, added, audit, _, expected),) = cases(raw, CASES[:1], context)
    data = case_metadata(branch, added, audit, expected)
    probes = []
    for root in (True, False):
        for name, model in (("base", base), ("local_and_shared", shared)):
            row = run_decision(model.clone(), threshold, root, budget)
            print(name, json.dumps(row), flush=True)
            probes.append({"arm": name} | row)
        if root and all(row["status"] == "INFEASIBLE" for row in probes):
            break
    return {
        "native_source_sha256": sha256(raw).hexdigest(),
        "ortools_version": ortools.__version__,
        "deterministic_budget_per_arm": budget,
        "case": data,
        "probes": probes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--decision", action="store_true")
    modes.add_argument("--check", action="store_true")
    args = parser.parse_args()
    require(0 < args.budget < float("inf"), "expected a finite positive deterministic budget")
    raw = read_model(args.source)
    if args.check:
        static_report(raw, args.budget, json.loads(gzip.decompress(args.receipt.read_bytes())))
        return
    with args.receipt.open("xb") as out:
        results = decisions(raw, args.budget) if args.decision else static_report(raw, args.budget)
        out.write(gzip.compress(json.dumps(results, sort_keys=True).encode(), mtime=0))


if __name__ == "__main__":
    main()
