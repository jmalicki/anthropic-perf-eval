"""Strengthen the native H882 graded overload model with drop-aware service."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
import runpy

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from endpoint import WEIGHT, objective_cap, read_model, require, resource_issues, tighten
from exact_terminal_shifts import audit, channel
from global_service import geometry, relative_bounds
from joint_flow import hint_values, replay
from optimizer import MAX, add_prefix_work, linear, new_var
from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.solver_budget import budget_stop

HERE = Path(__file__).resolve().parent
DROPS = HERE.parent / "native-overload-drops"
HORIZON, WIDTH = 882, 14
ALU, VALU = "cumul_alu", "cumul_valu"
SERVED_SHA = "de4aa8736ff46dd6423d43dbe56840d9977c2d1dcaa31a1e5c859dd4bbe9c0dc"
LAUNCH_SHA = "51cdfb825f7e919db4989ef9426611ea98cf3a0ba3eec2cab4ad78dff5b74bf7"
WALL_BACKSTOP = 300


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def guarded_issue_bounds(source, goal, selection):
    # Both closures inspect only linear timing, lin_max and source literals.
    derived = cp_model_pb2.CpModelProto()
    derived.CopyFrom(source)
    add_choice_lags(derived, {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]})
    end, bounds, _, _, conditional = relative_bounds(derived, goal)
    relative = {i.interval: i for i in resource_issues(source, bounds, conditional)}
    objective_cap(derived, HORIZON)
    _, _, bounds, _, _, conditional = tighten(derived)
    absolute = resource_issues(source, bounds, conditional)
    by_id = {i.interval: i for i in absolute}
    weights = Counter()
    for issue in absolute:
        if issue.resource in WEIGHT and issue.guard is not None:
            weights[issue.guard] += WEIGHT[issue.resource]

    checked = []
    for item in selection:
        interval = item["interval"]
        issue = by_id[interval]
        distance = end - relative[interval].deadline
        require(issue.resource == item["resource"], "drop resource differs from source")
        require(issue.guard is None or weights[issue.guard] == weights[~issue.guard], "drop outside core demand")
        require(issue.release >= WIDTH and distance >= 4, "drop may reach an endpoint")
        checked.append([interval, issue.resource, issue.release, distance])
    return absolute, weights, checked


def check_replacements(source, model, selection):
    positions = {name: {item["position"] for item in selection if item["resource"] == name} for name in WEIGHT}
    require(source.variables == model.variables[: len(source.variables)], "changed native variables")
    for native, relaxed in zip(source.constraints, model.constraints[: len(source.constraints)], strict=True):
        if native.name not in WEIGHT:
            require(native == relaxed, "changed a native row outside the arithmetic cumulatives")
            continue
        original = native.cumulative.intervals
        updated = relaxed.cumulative.intervals
        require(
            len(original) == len(updated)
            and native.cumulative.capacity == relaxed.cumulative.capacity
            and native.cumulative.demands == relaxed.cumulative.demands,
            "changed arithmetic capacity or demand",
        )
        for pos, (before, after) in enumerate(zip(original, updated, strict=True)):
            if pos in positions[native.name]:
                require(
                    after >= len(source.constraints)
                    and source.constraints[before].interval == model.constraints[after].interval,
                    "arithmetic clone lost the original timing",
                )
            else:
                require(before == after, "changed an unselected resource occurrence")


def exact_prefix(model, issues, weights):
    start = len(model.variables)
    weighted, _ = add_prefix_work(model, issues, WIDTH)
    events = {v.name: i for i, v in enumerate(model.variables) if i >= start}
    counts = Counter()
    for i in issues:
        if i.resource != VALU or i.release >= WIDTH:
            continue
        if i.guard is not None and weights[i.guard] != weights[~i.guard]:
            continue
        name = (
            f"prefix_clock_{i.start}_lt_{WIDTH}"
            if i.guard is None
            else f"prefix_issue_{i.start}_guard_{i.guard}_lt_{WIDTH}"
        )
        counts[events[name]] += 1
    hint = hint_values(model)
    vector = new_var(model, "grade_prefix_vectors", 0, 6 * WIDTH, sum(hint[i] * k for i, k in counts.items()))
    linear(model, "count_grade_startup_vectors", [(vector, 1), *((i, -k) for i, k in counts.items())], 0, 0)
    return weighted, vector


def middle_optional_terms(optional, width):
    """Charge only issues whose active window lies inside [width, M-3)."""
    return [(bit, 1) for bit, (release, distance) in sorted(optional.items()) if release >= width and distance >= 4]


def count_terms(model, name, terms, capacity):
    hint = hint_values(model)
    counter = new_var(model, name, 0, capacity, sum(hint[i] * k for i, k in terms))
    linear(model, "count_" + name, [(counter, 1), *((i, -k) for i, k in terms)], 0, 0)
    return counter


def build(raw, archive):
    native = cp_model_pb2.CpModelProto.FromString(raw)
    overload = runpy.run_path(str(DROPS / "study.py"))
    source_sha = sha256(raw).hexdigest()
    require(
        source_sha == overload["SHA"] == archive["source_sha256"] and archive["target"] == HORIZON,
        "wrong native source",
    )
    donor = next(w for w in archive["witnesses"] if w["label"] == "advance-542")
    values = donor["assignment"][: len(native.variables)]
    selected = overload["select_overloads"](native, values)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    drops = overload["transform"](model, values, selected, served=True)
    require(digest(model) == SERVED_SHA, "served model differs from the archived #546 experiment")
    check_replacements(native, model, selected)

    goal, shifts, optional, drain, vectors = geometry(raw)
    require(
        native.variables[goal].domain[0] >= WIDTH + 3 and not drain["conditional_exclusions"],
        "unsupported endpoint geometry",
    )
    choices, fixed_alu, _ = audit(native, goal, shifts)
    issues, weights, audit_rows = guarded_issue_bounds(native, goal, selected)
    require(sum(WEIGHT[r] for _, r, *_ in audit_rows) == 62, "unexpected capacity-drop weights")

    # The existing exact owner/date channel needs the graded seed's original
    # clock/mode values for its hint, while proof extraction uses the raw source.
    reference_assignment = cp_model_pb2.CpModelProto()
    reference_assignment.CopyFrom(native)
    del reference_assignment.solution_hint.vars[:]
    del reference_assignment.solution_hint.values[:]
    reference_assignment.solution_hint.vars.extend(range(len(values)))
    reference_assignment.solution_hint.values.extend(values)
    terminal_shifts, date_events = channel(reference_assignment, model, goal, choices)
    terminal = count_terms(
        model, "grade_terminal_opportunities", [(v, 3 if d == 1 else 1) for (_, d), v in date_events.items()], 8
    )
    short_terms = middle_optional_terms(optional, 4)
    require(len(short_terms) == len(optional), "an optional issue may reach a short endpoint")
    optional_count = count_terms(model, "grade_optional_vectors", short_terms, len(short_terms))
    middle_terms = middle_optional_terms(optional, WIDTH)
    middle_optional_count = count_terms(model, "grade_middle_optional_vectors_14", middle_terms, len(middle_terms))
    excluded_middle_bits = dict(short_terms).keys() - dict(middle_terms).keys()
    prefix, vector_prefix = exact_prefix(model, issues, weights)
    drop_by_resource = {
        resource: [bit for bit, item in zip(drops, selected, strict=True) if item["resource"] == resource]
        for resource in WEIGHT
    }
    alu_drops, vector_drops = [
        count_terms(
            model, f"grade_{name}_drops", [(b, 1) for b in drop_by_resource[resource]], len(drop_by_resource[resource])
        )
        for name, resource in (("alu", ALU), ("vector", VALU))
    ]
    total = count_terms(model, "grade_total_drops", [(alu_drops, 1), (vector_drops, 1)], len(drops))
    baseline = cp_model_pb2.CpModelProto()
    baseline.CopyFrom(model)
    lanes = WEIGHT[VALU]
    alu_terms = [
        (goal, 12),
        (prefix, 1),
        (vector_prefix, -lanes),
        (terminal_shifts, lanes),
        (shifts, -lanes),
        (alu_drops, 1),
    ]
    vector_terms = [
        (goal, 6),
        (shifts, 1),
        (terminal, 1),
        (terminal_shifts, -1),
        (vector_drops, 1),
    ]
    linear(model, "grade_width14_alu_service", alu_terms, fixed_alu + 12 * (WIDTH + 3), MAX)
    linear(
        model,
        "grade_width14_vector_service",
        [*vector_terms, (vector_prefix, 1), (middle_optional_count, -1)],
        vectors + 6 * (WIDTH + 3),
        MAX,
    )
    weighted_demand = drain["required_arithmetic_lanes"]
    weighted_terms = [(goal, 60), (terminal, lanes), (alu_drops, 1), (vector_drops, lanes)]
    linear(
        model,
        "grade_width14_weighted_service",
        [*weighted_terms, (prefix, 1), (middle_optional_count, -lanes)],
        weighted_demand + 60 * (WIDTH + 3),
        MAX,
    )
    # Bound the literal objective directly. The six vector drops can each
    # contribute at most seven extra weighted lanes beyond their unit cost.
    linear(
        model,
        "grade_width14_unit_drop_lower",
        [(goal, 60), (middle_optional_count, -lanes), (terminal, lanes), (prefix, 1), (total, 1)],
        weighted_demand + 60 * (WIDTH + 3) - (lanes - 1) * len(drop_by_resource[VALU]),
        MAX,
    )
    launch_receipt = (HERE / "global-service-certificate.json").read_bytes()
    require(sha256(launch_receipt).hexdigest() == LAUNCH_SHA, "unexpected startup certificate")
    launch = json.loads(launch_receipt)
    require(
        launch["source_sha256"] == source_sha
        and launch["weighted_prefix"]["status"] == launch["vector_prefix"]["status"] == "OPTIMAL",
        "unproved startup lane bound",
    )
    linear(
        model,
        "grade_width3_weighted_service",
        [*weighted_terms, (optional_count, -lanes)],
        weighted_demand + 6 * 60 - launch["weighted_prefix"]["upper"],
        MAX,
    )
    linear(
        model,
        "grade_width4_vector_service",
        [*vector_terms, (optional_count, -1)],
        vectors + 7 * 6 - launch["vector_prefix"]["bound"],
        MAX,
    )

    hint = hint_values(model)
    require(not replay(model, hint)["violations"], "augmented 20-drop seed rejected")
    mix = {model.variables[i].name: hint[i] for i in (shifts, optional_count, prefix, vector_prefix)}
    summary = {
        "source_sha256": source_sha,
        "source_served_sha256": SERVED_SHA,
        "audited_drops": audit_rows,
        "hint_mix": mix,
        "width4_optional_issue_count": len(short_terms),
        "width14_middle_optional_issue_count": len(middle_terms),
        "width14_excluded_optional_guards": [
            [native.variables[b].name, *optional[b]] for b in sorted(excluded_middle_bits)
        ],
        "hint_width14_middle_optional_count": hint[middle_optional_count],
        "hint_drop_counts": [hint[alu_drops], hint[vector_drops], hint[total]],
        "hint_terminal_opportunities": hint[terminal],
        "hint_terminal_shifts": hint[terminal_shifts],
        "baseline_sha256": digest(baseline),
        "candidate_sha256": digest(model),
    }
    return baseline, model, mix, summary


def optimize(model, raw, budget, output):
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.max_deterministic_time = budget
    p.max_time_in_seconds = WALL_BACKSTOP
    p.log_search_progress = True
    p.log_to_stdout = False
    log = []
    solver.log_callback = log.append
    status = solver.solve(to_solver_model(model))
    response = solver.response_proto
    name = solver.status_name(status)
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    if feasible:
        values = list(response.solution)
        require(not replay(model, values)["violations"], "reported optimizer witness failed replay")
        cost = sum(values[i] for i in model.objective.vars)
        require(cost == solver.objective_value, "reported cost differs from the drop assignment")
        if cost == 0:
            original = cp_model_pb2.CpModelProto.FromString(raw)
            require(
                not replay(original, values[: len(original.variables)])["violations"], "zero-drop native replay failed"
            )
        output.write_text(json.dumps(values) + "\n")
    return {
        "status": name,
        "stop": budget_stop(name, response.deterministic_time, budget, response.wall_time, WALL_BACKSTOP),
        "deterministic_time": response.deterministic_time,
        "budget": budget,
        "objective": solver.objective_value if feasible else None,
        "bound": solver.best_objective_bound,
        "branches": response.num_branches,
        "conflicts": response.num_conflicts,
        "lp_iterations": response.num_lp_iterations,
        "complete_hint_accepted": any("hint is complete and is feasible" in s for s in log),
        "presolved_hint_incomplete": any("hint is incomplete" in s for s in log),
    }


def main():
    from cpsat_lab import compare_models

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("witness", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", action="store_true")
    parser.add_argument("--optimize", action="store_true")
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    require(0 < args.budget < float("inf"), "expected positive finite deterministic budget")
    require(not args.output.exists(), "output directory already exists")
    raw = read_model(args.source)
    archive = json.loads(gzip.decompress(args.witness.read_bytes()))
    baseline, candidate, mix, summary = build(raw, archive)
    args.output.mkdir()
    summary["ortools_version"] = ortools.__version__
    (args.output / "construction.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary), flush=True)

    if args.root:
        project = [
            r"grade_.*_drops",
            r"grade_terminal_.*",
            r"capacity_drop_.*",
            r"makespan|total_shifted_ops",
            r"prefix_core_work_14|grade_prefix_vectors|grade_optional_vectors|grade_middle_optional_vectors_14",
        ]
        for label, fix in (
            ("seed-mix", mix),
            ("shift-904", {"total_shifted_ops": mix["total_shifted_ops"]}),
            ("free-mix", {}),
        ):
            report = compare_models(
                baseline,
                candidate,
                project=project,
                fix=fix,
                stage="root",
                retain_domains=True,
                deterministic_budget=args.budget,
            )
            report.write_details(args.output / f"{label}-root.json")
            print(json.dumps({label: report.report}), flush=True)
    if args.optimize:
        for label, model in (("baseline", baseline), ("candidate", candidate)):
            result = optimize(model, raw, args.budget, args.output / f"{label}-solution.json")
            (args.output / f"{label}.json").write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps({label: result}), flush=True)


if __name__ == "__main__":
    main()
