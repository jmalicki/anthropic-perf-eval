"""Add a source-checked scalar startup/middle/drain bound after the vector service model."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHT, objective_cap, read_model, require, resource_issues, tighten
from optimizer import MIN, linear
from startup_compare import check_guard, unique_variable
from scripts.research.cpsat_incumbent_neighborhood import enabled, hint_values

HERE = Path(__file__).parent


def audit_source(source):
    """Check the original ALU workload and its H882 pre-final clock bounds."""
    _, _, bounds, _, _, conditional = tighten(source)
    issues = resource_issues(source, bounds, conditional)
    weights = Counter()
    for issue in issues:
        if issue.guard is not None and issue.resource in WEIGHT:
            weights[issue.guard] += WEIGHT[issue.resource]
    core = [i for i in issues if i.resource in WEIGHT and (i.guard is None or weights[i.guard] == weights[~i.guard])]
    alu = [i for i in core if i.resource == "cumul_alu"]
    fixed = sum(i.guard is None for i in alu)
    groups = Counter(i.guard for i in alu if i.guard is not None)
    require(
        fixed == 3239 and all(g >= 0 and amount == 8 for g, amount in groups.items()),
        "expected 3239 mandatory ALU and eight scalar lanes per positive shift",
    )
    shifts = unique_variable(source, "total_shifted_ops")
    totals = [r for r in source.constraints if r.name == "total_shifted_ops_definition"]
    require(
        len(totals) == 1 and totals[0].HasField("linear") and not totals[0].enforcement_literal,
        "missing unconditional shift equality",
    )
    equality = totals[0].linear
    observed = Counter()
    for v, k in zip(equality.vars, equality.coeffs, strict=True):
        observed[v] += k
    expected_terms = Counter({g: 1 for g in groups})
    expected_terms[shifts] -= 1
    require(
        list(equality.domain) == [0, 0] and observed == expected_terms,
        "core ALU guards disagree with the original total shift equality",
    )
    row = [r for r in source.constraints if r.name == "cumul_alu"]
    require(
        len(row) == 1 and row[0].HasField("cumulative") and not row[0].enforcement_literal,
        "expected one unconditional ALU cumulative",
    )
    capacity = row[0].cumulative.capacity
    require(not capacity.vars and not capacity.coeffs and capacity.offset == 12, "expected ALU capacity 12")

    capped = cp_model_pb2.CpModelProto()
    capped.CopyFrom(source)
    objective_cap(capped, 882)
    _, _, tight, _, _, conditional = tighten(capped)
    capped_issues = resource_issues(capped, tight, conditional)
    by_id = {i.interval: i for i in capped_issues}
    require(len(by_id) == len(capped_issues) and all(i.interval in by_id for i in core), "missing core issue after cap")
    # Under H<=882 every original core arithmetic issue is in [0,880]: the
    # final tick 881 is empty, leaving at most two of the final three ALU ticks.
    require(
        all(0 <= by_id[i.interval].release <= by_id[i.interval].deadline <= 880 for i in core),
        "a core issue may occur outside the checked pre-final window",
    )
    return core, alu, fixed, groups, shifts


def scalar_cut(model, shifts, vector, prefix, guard):
    """Append the guarded consequence of the checked scalar capacity accounting."""
    linear(model, "scalar_startup_shift_bound", [(shifts, 8), (vector, 8), (prefix, -1)], MIN, 7165, guard)


def build(raw, vector_wire):
    """Keep #545 byte-identical as the prefix and add only one guarded row."""
    expected = json.loads((HERE / "vector-service.json").read_text())
    require(sha256(raw).hexdigest() == expected["source_sha256"], "unexpected original source")
    require(sha256(vector_wire).hexdigest() == expected["model_sha256"], "unexpected #545 vector model")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(vector_wire)
    require(list(model.variables[: len(source.variables)]) == list(source.variables), "source variable prefix differs")
    core, alu, fixed, groups, shifts = audit_source(source)
    guard = unique_variable(model, "makespan_le_882")
    check_guard(model, guard, unique_variable(source, "makespan"))
    prefix = unique_variable(model, "prefix_core_work_14")
    vector = unique_variable(model, "prefix_core_valu_14")
    require(unique_variable(model, "total_shifted_ops") == shifts, "shift index changed")
    # Independently bind both inherited counters to exactly the source core issues.
    events = {}
    for i, variable in enumerate(model.variables):
        if variable.name.startswith(("prefix_clock_", "prefix_issue_")):
            require(variable.name not in events, "duplicate prefix event name")
            events[variable.name] = i
    expected_p = Counter({prefix: 1})
    expected_v = Counter({vector: 1})
    for issue in core:
        if issue.release >= 14:
            continue
        name = (
            f"prefix_clock_{issue.start}_lt_14"
            if issue.guard is None
            else f"prefix_issue_{issue.start}_guard_{issue.guard}_lt_14"
        )
        require(name in events, f"missing source core prefix event {name}")
        expected_p[events[name]] -= WEIGHT[issue.resource]
        if issue.resource == "cumul_valu":
            expected_v[events[name]] -= 1
    for counter, expected_row, row_name in (
        (prefix, expected_p, "total_prefix_core_work"),
        (vector, expected_v, "count_core_startup_valu"),
    ):
        rows = [
            r for r in model.constraints if r.name == row_name and r.HasField("linear") and counter in r.linear.vars
        ]
        require(len(rows) == 1 and not rows[0].enforcement_literal, f"missing {row_name}")
        expression = rows[0].linear
        actual = Counter()
        for variable, coefficient in zip(expression.vars, expression.coeffs, strict=True):
            actual[variable] += coefficient
        require(list(expression.domain) == [0, 0] and actual == expected_row, f"incorrect {row_name}")
    # Cross-check the source incumbent against both exact issue-count identities.
    hint = hint_values(source)
    require(all(v is not None for v in hint), "source hint is incomplete")
    source_s = hint[shifts]
    active_alu = sum(i.guard is None or enabled([i.guard], hint) for i in alu)
    require(active_alu == fixed + 8 * source_s, "source hint violates ALU workload identity")
    early_alu = sum(hint[i.start] < 14 and (i.guard is None or enabled([i.guard], hint)) for i in alu)
    vector_core = [i for i in core if i.resource == "cumul_valu"]
    early_vector = sum(hint[i.start] < 14 and (i.guard is None or enabled([i.guard], hint)) for i in vector_core)
    model_hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    require(
        model_hint.get(prefix) == early_alu + 8 * early_vector and model_hint.get(vector) == early_vector,
        "inherited prefix counters disagree with source hint",
    )
    # At H=882: 3239+8S <= (P-8V) + 865*12 + 2*12.
    middle = (882 - 3 - 14) * 12
    drain = 2 * 12
    ceiling = middle + drain - fixed
    require(ceiling == 7165, "unexpected scalar ceiling")
    scalar_cut(model, shifts, vector, prefix, guard)
    return model, {
        "source_sha256": sha256(raw).hexdigest(),
        "baseline_sha256": sha256(vector_wire).hexdigest(),
        "model_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        "hint_shifts": source_s,
        "hint_total_core_alu": active_alu,
        "hint_prefix_core_alu": early_alu,
        "hint_prefix_core_valu": early_vector,
        "mandatory_core_alu": fixed,
        "shift_guards": len(groups),
        "alu_per_shift": 8,
        "horizon": 882,
        "prefix_ticks": 14,
        "middle_alu_capacity": middle,
        "drain_alu_capacity": drain,
        "last_core_issue_tick_max": 880,
        "scalar_ceiling": ceiling,
        "added_variables": len(model.variables) - len(cp_model_pb2.CpModelProto.FromString(vector_wire).variables),
        "added_constraints": 1,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("vector_model", type=Path)
    parser.add_argument(
        "--input-service",
        action="store_true",
        help="interpret input as the weighted service proto and reconstruct the unchanged #545 model",
    )
    parser.add_argument("--write-model", type=Path, help="write the new model to a new binary file")
    parser.add_argument("--diagnose", action="store_true")
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    raw = read_model(args.source)
    baseline = args.vector_model.read_bytes()
    if args.input_service:
        from vector_service import build as build_vector

        vector_model, _ = build_vector(raw, baseline)
        baseline = vector_model.SerializeToString(deterministic=True)
    model, summary = build(raw, baseline)
    if args.write_model:
        with args.write_model.open("xb") as output:
            output.write(model.SerializeToString(deterministic=True))
    print(json.dumps({"construction": summary}), flush=True)
    if args.diagnose:
        from cpsat_lab import compare_models

        report = compare_models(
            baseline,
            model,
            stage="root",
            deterministic_budget=args.budget,
            project="^total_shifted_ops$",
            fix={"prefix_core_valu_14": 72},
            upper={"makespan": 882, "prefix_core_work_14": 701},
        )
        print(json.dumps({"root": report.report}), flush=True)


if __name__ == "__main__":
    main()
