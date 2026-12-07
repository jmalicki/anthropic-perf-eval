"""Verify held-clock startup service bounds and emit their global vector cut."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_groups import choice_groups
from choice_lags import add_choice_lags
from drain import complement_rules
from endpoint import WEIGHT, close_bounds, read_model, require, signed_precedences
from global_service import geometry
from optimizer import MAX, MIN, linear, new_var
from joint_flow import hint_values, replay
from prefix import CAPACITY, project, task_list
from prefix_idle import check_assignment
from startup_choices import encoding_rows

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
HORIZON_ANCHORS = (20, 29, 33, 50, 54, 61, 72, 89, 120, 155, 299, 3832)
ANCHORS = {
    "cumul_alu": (20, 50, 61, 299, 72, 54, 155, 89, 120, 2),
    "cumul_valu": (50, 20, 61, 89, 72, 3832, 54, 29, 33, 0),
}


def clock_ceiling(source, tasks, engine, anchors, edges):
    original, ordinary, guarded = edges
    lower = original.copy()
    for i in anchors:
        require(source.variables[i].name == f"c{i}", "unexpected anchor identity")
        require(
            any(clock == i and kind in {"cumul_flow", "cumul_load"} for kind, clock, _ in tasks), "not a service clock"
        )
        lower[i] = max(lower[i], 7)
    lower = close_bounds(lower, ordinary, complement_rules(guarded))
    release = Counter()
    pending = Counter()
    for resource, clock, guard in tasks:
        if resource != engine:
            continue
        release_tick = max(
            lower[clock],
            max((lower[j] + lag for j, lag in guarded.get(clock, {}).get(guard, ())), default=0),
        )
        require(lower[clock] >= 0, "startup issue before tick zero")
        if release_tick <= 7:
            release[release_tick] += 1
            pending[guard] += 1
    backlog = rate_bound = 0
    for tick in range(8):
        backlog += release[tick]
        count = min(backlog, CAPACITY[engine])
        backlog -= count
        rate_bound += count
    guards = [
        {"literal": i, "name": source.variables[max(i, ~i)].name, "count": count}
        for i, count in sorted(pending.items(), key=lambda p: -1 if p[0] is None else p[0])
        if i is not None
    ]
    return pending, {
        "held_clocks": list(anchors),
        "min_clock": 7,
        "candidate_count": pending.total(),
        "unguarded_count": pending[None],
        "by_release": dict(sorted(release.items())),
        "rate_bound": rate_bound,
        "guarded_candidates": guards,
    }


def build(raw, prior):
    require(sha256(raw).hexdigest() == SOURCE == prior["source_sha256"], "wrong source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, shifts, optional, drain, vtotal = geometry(raw)
    require(source.variables[goal].domain[0] >= 11, "launch and drain overlap")
    require(vtotal == 6177 and drain["three_clock_arithmetic_upper"] == 64, "wrong global drain ledger")
    prefix = prior["vector_prefix"]
    require(
        prefix["source_sha256"] == SOURCE
        and prefix["status"] == "OPTIMAL"
        and prefix["width"] == 4
        and prefix["bound"] == 14
        and prefix["horizon"] == source.variables[goal].domain[-1],
        "wrong global W4 certificate",
    )
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, booleans)
    _, lower, ordinary, guarded = signed_precedences(source)
    tasks = task_list(source)
    reports = {}
    for engine, anchors in ANCHORS.items():
        pending, report = clock_ceiling(source, tasks, engine, anchors, (lower, ordinary, guarded))
        reports[engine] = report
        if engine == "cumul_valu":
            early_optional = [i for i in sorted(optional) if pending[i]]
            require(
                len(early_optional) == 3 and all(pending[i] == 1 for i in early_optional),
                "unexpected optional candidates",
            )
            require(pending.total() - len(early_optional) == 37, "unexpected compulsory vector ceiling")
            report["optional_guards"] = early_optional
        else:
            require(pending[None] == 24, "unexpected mandatory scalar candidates")
            choices = [i for i in pending if i is not None and pending[i] > 1]
            require(len(choices) == 12 and all(pending[i] == 8 for i in choices), "unexpected scalar groups")
            require(pending.total() - sum(pending[i] for i in choices) == 25, "unexpected residual scalars")
            report["scalar_choice_guards"] = sorted(choices)
    union = sorted(set(ANCHORS["cumul_valu"]) | set(ANCHORS["cumul_alu"]))
    union_census = {}
    union_reports = {}
    for engine in ANCHORS:
        union_census[engine], union_reports[engine] = clock_ceiling(
            source, tasks, engine, union, (lower, ordinary, guarded)
        )
    scalar_modes = reports["cumul_alu"]["scalar_choice_guards"]
    require(
        union_census["cumul_alu"] == Counter({None: 19, **dict.fromkeys(scalar_modes, 8)})
        and union_census["cumul_valu"]
        == Counter({None: 25, **dict.fromkeys([*(~i for i in scalar_modes), *early_optional], 1)}),
        "joint hold must leave complementary scalar and vector choices",
    )
    union_weight_upper = 19 + 8 * 37
    core_presence = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            core_presence[guard] += WEIGHT.get(engine, 0)
    unconditional = 0
    grouped = {}
    horizon_reports = {}
    for engine in ANCHORS:
        census, horizon_reports[engine] = clock_ceiling(
            source, tasks, engine, HORIZON_ANCHORS, (lower, ordinary, guarded)
        )
        unconditional += WEIGHT[engine] * census[None]
        for guard, count in census.items():
            if guard is not None and core_presence[guard] == core_presence[~guard]:
                index = max(guard, ~guard)
                grouped.setdefault(index, [0, 0])[int(guard >= 0)] += WEIGHT[engine] * count
    horizon_weight = unconditional + sum(max(counts) for counts in grouped.values())

    groups = choice_groups(source, dict.fromkeys(optional, 8))
    require(set(early_optional) <= groups.keys(), "early optional modes must own distinct consumer groups")
    shift_modes = {~guard for engine, _, guard in tasks if engine == "cumul_valu" and guard is not None and guard < 0}
    scalar_terms = Counter(guard for engine, _, guard in tasks if engine == "cumul_alu")
    require(
        scalar_terms[None] == 3239
        and len(shift_modes) == 3816
        and all(scalar_terms[guard] == 8 for guard in shift_modes),
        "unexpected original compulsory scalar work",
    )
    weighted = prior["weighted_prefix"]
    require(
        weighted["source_sha256"] == SOURCE
        and weighted["status"] == "OPTIMAL"
        and weighted["width"] == 3
        and weighted["upper"] == 74
        and weighted["horizon"] == source.variables[goal].domain[-1],
        "wrong global weighted launch certificate",
    )
    require(
        [(w["width"], w["upper"]) for w in prior["preceding_widths"]] == [(1, 8), (2, 40)]
        and all(
            w["source_sha256"] == SOURCE and w["status"] == "OPTIMAL" and w["horizon"] == weighted["horizon"]
            for w in prior["preceding_widths"]
        ),
        "wrong preceding weighted launch certificates",
    )
    core_weight = 8 * vtotal + scalar_terms[None]
    require(core_weight == drain["required_arithmetic_lanes"], "weighted source and scalar ledgers disagree")
    h882_k_upper = (74 + 60 * (882 - 6) + 64 - core_weight) // 8
    h882_scalar_floor = scalar_terms[None] + 8 * 905 - 12 * (882 - 3 - 8)
    require(h882_k_upper == 5 and h882_scalar_floor == 27, "unexpected H882 scalar coupling")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    vector_terms = [(goal, 6), (shifts, 1), *((g, -1) for g in sorted(optional))]
    floor = vtotal + 7 * 6 - 14 - 8
    require(floor == 6197 == prior["vector_rhs"], "wrong global vector RHS")
    linear(source, "relative_global_vector_service", vector_terms, floor, MAX)
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    advanced = {}
    for i in sorted(set(ANCHORS["cumul_valu"]) | set(ANCHORS["cumul_alu"])):
        lit = new_var(source, f"w8_service_c{i}_le_6", 0, 1, hint[i] <= 6)
        linear(source, "w8_service_advanced", [(i, 1)], MIN, 6, lit)
        linear(source, "w8_service_held", [(i, 1)], 7, MAX, ~lit)
        advanced[i] = lit
    # Consolidate the three positive credits against their negative K terms.
    lifted = dict(vector_terms)
    for i in early_optional:
        del lifted[i]
    lifted.update((advanced[i], 1) for i in ANCHORS["cumul_valu"])
    baseline_rows = len(source.constraints)
    linear(source, "relative_anchored_vector_service_w8", sorted(lifted.items()), floor + 1, MAX)
    require(set(scalar_modes) <= shift_modes, "scalar candidates must activate original shift choices")
    scalar_held_unrounded = scalar_terms[None] + 12 * 11 - 64 + 8 * (vtotal - 38 + 6 * 11) - 25
    scalar_held_floor = 4 * -(-scalar_held_unrounded // 4)
    global_weighted_floor = core_weight + 60 * 6 - 74 - 64
    require(global_weighted_floor == 52877 == prior["arithmetic_rhs"], "wrong global weighted RHS")
    horizon_lower = -(-global_weighted_floor // 60)
    h882_startup_required = core_weight - 60 * (882 - 11) - 64
    require(
        horizon_lower == 882 and horizon_weight == 330 < h882_startup_required == 331,
        "the held-clock cohort does not exclude H882",
    )
    scalar_advance = scalar_held_floor - 4 * -(-global_weighted_floor // 4)
    require(scalar_held_floor == 52924 and scalar_advance == 44, "unexpected scalar row constants")
    scalar_cut = [
        (goal, 60),
        *((i, -8) for i in sorted(optional)),
        *((i, 8) for i in scalar_modes),
        *((advanced[i], scalar_advance) for i in ANCHORS["cumul_alu"]),
    ]
    linear(source, "relative_anchored_scalar_service_w8", scalar_cut, scalar_held_floor, MAX)
    require(not replay(source, hint_values(source))["violations"], "extended original hint failed replay")
    return (
        source,
        baseline_rows,
        {
            "source_sha256": SOURCE,
            "candidate_sha256": sha256(source.SerializeToString(deterministic=True)).hexdigest(),
            "makespan_domain": list(source.variables[goal].domain),
            "baseline_floor": floor,
            "anchored_floor": floor + 1,
            "scalar_anchor_floor": scalar_held_floor,
            "scalar_advance_credit": scalar_advance,
            "prior_weighted_floor": global_weighted_floor,
            "bounds": reports,
            "horizon_only": {
                "anchors": list(HORIZON_ANCHORS),
                "minimum_all_horizon": horizon_lower,
                "core_weight_floor_h882": h882_startup_required,
                "core_weight_upper_held": horizon_weight,
                "unguarded_core_weight": unconditional,
                "weighted_core_by_guard_polarity": grouped,
                "bounds": horizon_reports,
            },
            "joint_held_bounds": {
                "union_clocks": union,
                "core_weight_upper": union_weight_upper,
                "required_60M_minus_8K_excluding_early": core_weight + 60 * 11 - 64 - union_weight_upper,
                "bounds": union_reports,
            },
            "joint_h882_certificate": {
                "core_weight": core_weight,
                "compulsory_alu_constant": scalar_terms[None],
                "compulsory_alu_per_shift": 8,
                "middle_alu_slots_after_w8": 12 * (882 - 3 - 8),
                "drain_weight_upper": 64,
                "forced_drain_vectors": 8,
                "k_upper": h882_k_upper,
                "k_lower_per_early_optional": 2,
                "early_group_consumer_sizes": {i: len(groups[i]) for i in early_optional},
                "w8_alu_floor_constant": h882_scalar_floor,
                "w8_alu_floor_per_early_optional": 16,
            },
        },
    )


def projected_decision(raw, report, max_optional, budget, *, joint=False):
    """Check the anchored W8 relaxation with all other original guards open."""
    require(0 < budget < float("inf"), "expected a positive finite deterministic budget")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, booleans)
    _, lower, ordinary, guarded = signed_precedences(source)
    for i in ANCHORS["cumul_valu"]:
        lower[i] = max(lower[i], 7)
    lower = close_bounds(lower, ordinary, complement_rules(guarded))
    tasks = task_list(source)
    symbols = {}
    earlier = {1: 8, 2: 40, 3: 74} if joint else {}
    model = project(source, lower, ordinary, guarded, tasks, 8, earlier, artifacts=symbols)
    model.clear_objective()
    encoding_rows(source, model, symbols["guards"])
    optional = report["bounds"]["cumul_valu"]["optional_guards"]
    early_count = sum(symbols["guards"][i] for i in optional)
    if max_optional < len(optional):
        model.add(early_count <= max_optional)
    by_tick = [[] for _ in range(8)]
    for (j, tick), issue in symbols["issues"].items():
        if tasks[j][0] == "cumul_valu":
            by_tick[tick].append(issue)
    model.add(sum(term for tick in by_tick[:4] for term in tick) == 14)
    for tick in by_tick[4:]:
        model.add(sum(tick) == 6)
    if joint:
        charge = Counter()
        for engine, _, guard in tasks:
            if guard is not None:
                charge[guard] += WEIGHT.get(engine, 0)
        scalar = []
        for (j, _), issue in symbols["issues"].items():
            engine, _, guard = tasks[j]
            if engine == "cumul_alu" and (guard is None or charge[guard] == charge[~guard]):
                scalar.append(issue)
        model.add(early_count >= 1)
        model.add(sum(scalar) >= 27 + 16 * early_count)
    wire = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    result = {
        "source_sha256": SOURCE,
        "model_sha256": sha256(wire.SerializeToString(deterministic=True)).hexdigest(),
        "maximum_early_optional_modes": max_optional,
        "joint_scalar_floor": "27+16e" if joint else None,
        "status": solver.status_name(status),
        "deterministic_budget": budget,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "variables": len(wire.variables),
        "rows": len(wire.constraints),
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(solver.response_proto.solution)
        check_assignment(model, values)
        result["assignment"] = values
        result["calendar"] = [
            (*tasks[j], tick) for (j, tick), issue in symbols["issues"].items() if values[issue.index]
        ]
        result["selected_early_optional_modes"] = [i for i in optional if values[symbols["guards"][i].index]]
        observations = Counter((resource, tick) for resource, _, _, tick in result["calendar"])
        result["physical_issue_counts"] = {
            resource: [observations[resource, tick] for tick in range(8)] for resource in CAPACITY
        }
    return result


def compare_root(candidate, baseline_rows, report, budget):
    from cpsat_lab import compare_models

    vector_candidate = cp_model_pb2.CpModelProto()
    vector_candidate.CopyFrom(candidate)
    require(vector_candidate.constraints[-1].name == "relative_anchored_scalar_service_w8", "expected scalar row last")
    del vector_candidate.constraints[baseline_rows + 1 :]
    baseline = cp_model_pb2.CpModelProto()
    baseline.CopyFrom(vector_candidate)
    del baseline.constraints[baseline_rows:]
    (balance,) = [r for r in baseline.constraints if r.name == "relative_global_vector_service"]
    terms = [
        (i, k)
        for i, k in zip(balance.linear.vars, balance.linear.coeffs, strict=True)
        if candidate.variables[i].name != "makespan"
    ]
    optional = report["bounds"]["cumul_valu"]["optional_guards"]
    for model in (baseline, vector_candidate):
        count = new_var(model, "w8_early_optional_count", 0, len(optional))
        linear(model, "w8_early_optional_query_count", [(count, -1), *((i, 1) for i in optional)], 0, 0)
        linear(model, "w8_zero_slack_query", terms, 905, 905)
    query = {f"w8_service_c{i}_le_6": 0 for i in ANCHORS["cumul_valu"]} | {"makespan": 882}
    comparison = compare_models(
        baseline,
        vector_candidate,
        fix=query,
        project="w8_early_optional_count",
        stage="root",
        deterministic_budget=budget,
        retain_domains=True,
    )
    return {"report": comparison.report, "domains": comparison.domains}


def compare_scalar_root(candidate, baseline_rows, report, budget):
    from cpsat_lab import compare_models

    scalar_candidate = cp_model_pb2.CpModelProto()
    scalar_candidate.CopyFrom(candidate)
    del scalar_candidate.constraints[baseline_rows]
    baseline = cp_model_pb2.CpModelProto()
    baseline.CopyFrom(scalar_candidate)
    del baseline.constraints[baseline_rows:]
    scalar = scalar_candidate.constraints[baseline_rows]
    require(scalar.name == "relative_anchored_scalar_service_w8", "expected scalar row")
    terms = list(zip(scalar.linear.vars, scalar.linear.coeffs, strict=True))
    difference = [(i, k // 8) for i, k in terms if abs(k) == 8]
    negative = [(i, k) for i, k in terms if k in (60, -8)]
    lower = sum(k for _, k in difference if k < 0)
    upper = sum(k for _, k in difference if k > 0)
    for model in (baseline, scalar_candidate):
        counter = new_var(model, "w8_scalar_J_minus_K", lower, upper)
        linear(model, "w8_scalar_difference_query", [(counter, -1), *difference], 0, 0)
        linear(model, "relative_global_arithmetic_service", negative, report["prior_weighted_floor"], MAX)
    query = {f"w8_service_c{i}_le_6": 0 for i in ANCHORS["cumul_alu"]}
    comparison = compare_models(
        baseline,
        scalar_candidate,
        fix=query,
        upper={"makespan": 882},
        project="w8_scalar_J_minus_K",
        stage="root",
        deterministic_budget=budget,
        retain_domains=True,
    )
    return {"report": comparison.report, "domains": comparison.domains}


def build_horizon_candidate(raw, report):
    control = cp_model_pb2.CpModelProto.FromString(raw)
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    (goal,) = [i for i, v in enumerate(control.variables) if v.name == "makespan"]
    hint = dict(zip(control.solution_hint.vars, control.solution_hint.values, strict=True))
    held = report["horizon_only"]
    require(
        tuple(held["anchors"]) == HORIZON_ANCHORS and held["core_weight_upper_held"] < held["core_weight_floor_h882"],
        "unverified horizon anchors",
    )
    row = [(goal, 1)]
    for i in HORIZON_ANCHORS:
        lit = new_var(candidate, f"w8_cut_c{i}_le_6", 0, 1, hint[i] <= 6)
        linear(candidate, "w8_cut_advanced", [(i, 1)], MIN, 6, lit)
        linear(candidate, "w8_cut_held", [(i, 1)], 7, MAX, ~lit)
        row.append((lit, 1))
    linear(candidate, "w8_one_anchor_advances_at_h882", row, held["minimum_all_horizon"] + 1, MAX)
    require(not replay(candidate, hint_values(candidate))["violations"], "horizon cut rejects complete original hint")
    report["horizon_only"]["candidate_sha256"] = sha256(candidate.SerializeToString(deterministic=True)).hexdigest()
    return control, candidate


def compare_horizon_root(control, candidate, budget):
    from cpsat_lab import compare_models

    for model in (control, candidate):
        for clock in HORIZON_ANCHORS:
            linear(model, "w8_held_clock_query", [(clock, 1)], 7, MAX)
    comparison = compare_models(
        control,
        candidate,
        upper={"makespan": 882},
        project="makespan|total_shifted_ops",
        stage="root",
        deterministic_budget=budget,
        retain_domains=True,
    )
    return {"report": comparison.report, "domains": comparison.domains}


def verify_vector_receipt(result, receipt):
    construction = receipt["construction"]
    decision = receipt["decision"]
    expected_calendar = [
        (row["resource"], row["source_clock"], row["presence"], row["tick"]) for row in receipt["calendar"]
    ]
    require(
        result["model_sha256"] == construction["sha"]
        and result["variables"] == construction["vars"]
        and result["rows"] == construction["rows"]
        and result["status"] == decision["status"]
        and result["branches"] == decision["branches"]
        and result["conflicts"] == decision["conflicts"]
        and result["deterministic_time"] == decision["det"]
        and result["calendar"] == expected_calendar,
        "failed to reproduce the recorded vector projection",
    )


def main():
    here = Path(__file__).parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", default=here / "native-control.pb.gz")
    parser.add_argument("--prior", type=Path, default=here / "global-service-certificate.json")
    parser.add_argument("--export", type=Path)
    parser.add_argument("--root", action="store_true")
    parser.add_argument("--scalar-root", action="store_true")
    parser.add_argument("--horizon-root", action="store_true")
    parser.add_argument("--horizon-export", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--projection-max-optional", type=int, choices=range(4))
    parser.add_argument("--joint", action="store_true")
    parser.add_argument(
        "--vector-receipts", type=Path, help="verify the selected vector-only arm against archived data"
    )
    args = parser.parse_args()
    if not 0 < args.budget < float("inf"):
        parser.error("--budget must be finite and positive")
    if args.joint and args.projection_max_optional is None:
        parser.error("--joint requires --projection-max-optional")
    if args.vector_receipts and (args.projection_max_optional is None or args.joint or args.budget != 2):
        parser.error("--vector-receipts requires a vector-only projection and --budget 2")
    raw = read_model(args.source)
    model, baseline_rows, report = build(raw, json.loads(args.prior.read_text()))
    if args.export:
        with args.export.open("xb") as stream:
            stream.write(model.SerializeToString(deterministic=True))
    control, horizon = build_horizon_candidate(raw, report)
    if args.horizon_export:
        with args.horizon_export.open("xb") as stream:
            stream.write(horizon.SerializeToString(deterministic=True))
    print(json.dumps(report), flush=True)
    if args.horizon_root:
        print(json.dumps(compare_horizon_root(control, horizon, args.budget)), flush=True)
    if args.projection_max_optional is not None:
        result = projected_decision(raw, report, args.projection_max_optional, args.budget, joint=args.joint)
        if args.vector_receipts:
            receipts = json.loads(args.vector_receipts.read_text())
            verify_vector_receipt(result, receipts[str(args.projection_max_optional)])
            result["reproduced_archived_receipt"] = True
        print(json.dumps(result), flush=True)
    if args.root:
        print(json.dumps(compare_root(model, baseline_rows, report, args.budget)), flush=True)
    if args.scalar_root:
        print(json.dumps(compare_scalar_root(model, baseline_rows, report, args.budget)), flush=True)


if __name__ == "__main__":
    main()
