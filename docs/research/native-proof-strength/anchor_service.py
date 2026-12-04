"""Compile the ten-clock release certificate against the native vector service model."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import objective_cap, read_model, require
from choice_lags import add_choice_lags
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear, new_var
from prefix import task_list
from startup_compare import unique_variable
from startup_service import partial_mode_ceiling
from vector_service import build as build_vector

HERE = Path(__file__).parent


def build(raw, wire):
    model, vector = build_vector(raw, wire)
    fixture = json.loads((HERE / "startup-service-calendar.json").read_text())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    require(sha256(raw).hexdigest() == fixture["source_sha256"], "wrong source for the startup certificate")
    width, horizon = len(fixture["lanes"]), fixture["target"]
    require((width, horizon) == (14, 882), "unexpected proof coordinates")
    add_choice_lags(source, booleans)
    objective_cap(source, horizon)
    anchors = fixture["anchors"]
    dates = dict(zip(anchors["ids"], anchors["min_dates"], strict=True))
    for i, name in zip(anchors["ids"], anchors["clocks"], strict=True):
        require(source.variables[i].name == name, "wrong anchor clock")
    assumptions = dict.fromkeys(fixture["partial_mode_guards"], 0)
    require(assumptions.keys() <= booleans, "invalid source mode")
    tasks = task_list(source)
    free = partial_mode_ceiling(source, tasks, dates, {}, width)
    conditional = partial_mode_ceiling(source, tasks, dates, assumptions, width)
    middle = next(r for r in model.constraints if r.name == "prefix_and_drain_cover_middle")
    weighted_guard = unique_variable(model, "makespan_le_882")
    require(list(middle.enforcement_literal) == [weighted_guard], "missing short-horizon guard")
    weighted_floor = middle.linear.domain[0] - vector["credit_upper"]
    require(conditional["weighted"] < weighted_floor, "these mode and clock assumptions leave room for the workload")

    vector_row = model.constraints[-1]
    require(vector_row.name == "vector_startup_shift_and_store_credit", "missing source vector balance")
    credit = unique_variable(model, "arithmetic_drain_credit_882")
    prefix = unique_variable(model, "prefix_core_valu_14")
    shift = unique_variable(model, "total_shifted_ops")
    coefficients = dict(zip(vector_row.linear.vars, vector_row.linear.coeffs, strict=True))
    require(
        coefficients.pop(credit) == 1 and coefficients.pop(prefix) == coefficients.pop(shift) == 8,
        "unexpected vector balance",
    )
    require(all(k == -8 for k in coefficients.values()), "unexpected middle mode charge")
    numerator = vector_row.linear.domain[0] - vector["credit_upper"] - 8 * free["cumul_valu"]
    floor = -(-numerator // 8)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    held = []
    for i, tick in dates.items():
        flag = new_var(model, f"service_{source.variables[i].name}_ge_{tick}", 0, 1, hint[i] >= tick)
        linear(model, "service_at_or_after", [(i, 1)], tick, MAX, flag)
        linear(model, "service_advanced", [(i, 1)], MIN, tick - 1, ~flag)
        held.append(flag)
    baseline_rows = len(model.constraints)
    linear(
        model,
        "anchored_service_requires_shifts",
        [(shift, 1), *((g, -1) for g in sorted(coefficients))],
        floor,
        MAX,
        weighted_guard,
    )
    model.constraints[-1].enforcement_literal.extend(held)
    clause = model.constraints.add(name="anchored_service_requires_mode_change", enforcement_literal=[weighted_guard])
    clause.bool_or.literals.extend([*(~i for i in held), *sorted(assumptions)])
    solution = hint_values(model)
    require(not replay(model, solution)["violations"], "extended 883 schedule failed native replay")
    return (
        model,
        baseline_rows,
        dates,
        {
            "source_sha256": vector["source_sha256"],
            "vector_baseline_sha256": vector["model_sha256"],
            "model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
            "free_mode_ceiling": free,
            "conditional_ceiling": conditional,
            "shift_floor": floor,
            "charged_middle_vectors": len(coefficients),
            "held_clock_indicators": len(held),
            "mode_guard_indices": sorted(assumptions),
            "prefix_floor": weighted_floor,
            "replayed_makespan": solution[unique_variable(source, "makespan")],
        },
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("service_model", type=Path)
    p.add_argument("--root", action="store_true")
    p.add_argument("--budget", type=float, default=2)
    args = p.parse_args()
    raw = read_model(args.source)
    model, baseline_rows, dates, result = build(raw, args.service_model.read_bytes())
    print(json.dumps(result), flush=True)
    if args.root:
        from cpsat_lab import compare_models

        baseline = cp_model_pb2.CpModelProto()
        baseline.CopyFrom(model)
        del baseline.constraints[baseline_rows:]
        report = compare_models(
            baseline,
            model,
            fix={f"service_{model.variables[i].name}_ge_{t}": 1 for i, t in dates.items()},
            upper={"makespan": 882},
            project="^total_shifted_ops$",
            stage="root",
            deterministic_budget=args.budget,
        ).report
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
