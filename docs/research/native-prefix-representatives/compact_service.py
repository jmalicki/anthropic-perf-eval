"""Replace only the archived lower-bound service row's exact prefix operand."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from census import NATIVE, prefix_form
from endpoint import read_model, require
from optimizer import MAX
from scripts.research.cpsat_schedule_crossover import verify_assignment
from startup_compare import check_guard, unique_variable


def digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def make_compact(raw, exact_wire, receipt, *, form="earliest", ports=None):
    construction = receipt["construction"]
    require(sha256(raw).hexdigest() == construction["source_sha256"], "source archive differs")
    require(
        sha256(exact_wire).hexdigest() == receipt["unrestricted"]["candidate"]["sha256"], "exact service export differs"
    )
    exact = pb.CpModelProto.FromString(exact_wire)
    model = pb.CpModelProto.FromString(exact_wire)
    width, horizon = construction["width"], construction["horizon"]
    prefix = unique_variable(exact, f"prefix_core_work_{width}")
    guard = unique_variable(exact, f"makespan_le_{horizon}")
    require(horizon == 882, "expected the archived proof horizon")
    check_guard(exact, guard, exact.objective.vars[0])
    row = exact.constraints[-1]
    require(
        row.name == "prefix_and_drain_cover_middle"
        and row.HasField("linear")
        and list(row.enforcement_literal) == [guard]
        and row.linear.domain[-1] == MAX
        and list(row.linear.vars).count(prefix) == 1
        and row.linear.coeffs[list(row.linear.vars).index(prefix)] == 1,
        "exact prefix is not the positive operand of the guarded service floor",
    )
    vars_count = len(model.variables) - construction["new_variables"]
    row_count = len(model.constraints) - construction["new_constraints"]
    require(
        all(i == prefix or i < vars_count for i in row.linear.vars), "service row depends on another removed variable"
    )
    del model.variables[vars_count:]
    del model.constraints[row_count:]
    hint = [(i, v) for i, v in zip(model.solution_hint.vars, model.solution_hint.values, strict=True) if i < vars_count]
    model.ClearField("solution_hint")
    model.solution_hint.vars.extend(i for i, _ in hint)
    model.solution_hint.values.extend(v for _, v in hint)
    require(digest(model) == construction["baseline_sha256"], "recovered base differs from the archived optimizer")
    require(form in ("first-write", "earliest", "direct"), "expected a compact prefix form")
    new_prefix, stats = prefix_form(model, raw, width, form=form, ports=ports)
    if form == "first-write":
        model.variables[new_prefix].name = f"optimistic_prefix_core_work_{width}"
    copy = model.constraints.add()
    copy.CopyFrom(row)
    copy.linear.vars[list(copy.linear.vars).index(prefix)] = new_prefix

    values = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    full = [values.get(i, v.domain[0] if v.domain[0] == v.domain[-1] else None) for i, v in enumerate(model.variables)]
    verify_assignment(model, full)
    optimistic_work = values[new_prefix]
    return model, {
        "source_sha256": construction["source_sha256"],
        "baseline_sha256": construction["baseline_sha256"],
        "exact_sha256": sha256(exact_wire).hexdigest(),
        "candidate_sha256": digest(model),
        "horizon": horizon,
        "form": form,
        "exact_service_added_variables": construction["new_variables"],
        "exact_service_added_rows": construction["new_constraints"],
        "compact_service_added_variables": len(model.variables) - vars_count,
        "compact_service_added_rows": len(model.constraints) - row_count,
        "optimistic_prefix": stats,
        "hint_makespan": values[model.objective.vars[0]],
        "hint_assignment_verified_without_search": True,
        "required_prefix_before_optional": construction["minimum_prefix_before_optional"],
        "startup_deficit_at_target": construction["minimum_prefix_before_optional"] - optimistic_work,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("exact_service", type=Path)
    parser.add_argument("--write-model", type=Path)
    parser.add_argument("--form", choices=("earliest", "first-write", "direct"), default="earliest")
    args = parser.parse_args()
    receipt = json.loads((NATIVE / "prefix-service-receipt.json").read_text())
    model, report = make_compact(read_model(args.source), read_model(args.exact_service), receipt, form=args.form)
    if args.write_model:
        with args.write_model.open("xb") as stream:
            stream.write(model.SerializeToString(deterministic=True))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
