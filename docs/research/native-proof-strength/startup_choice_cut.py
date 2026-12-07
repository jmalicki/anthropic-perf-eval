"""Replay startup, middle, and drain certificates and link them into the unrestricted optimizer."""

import argparse
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_groups import add_group_budgets, choice_groups, group_summary
from choice_lags import add_choice_cut, add_source_lags, certify_middle, optional_lane_budget
from endpoint import read_model, require
from optimizer import prefix_core_expression
from prefix_compare import check_hint
from startup_choices import launch_bounds


def strengthen(raw, horizon, budget):
    proof, old = certify_middle(raw, horizon)
    rows = list(launch_bounds(raw, horizon, 3, budget))
    head = rows[-1]
    require(head["source_sha256"] == proof["source_sha256"] and head["horizon"] == horizon, "launch source mismatch")
    require(head["width"] == 3 and head["upper"] <= proof["head"]["upper"], "expected valid three-tick refinement")
    proof = proof | {"head": head, "prefix_proof_deterministic_time": sum(row["deterministic_time"] for row in rows)}
    model = cp_model_pb2.CpModelProto.FromString(raw)
    groups = choice_groups(model, proof["optional"])
    prefix, _ = prefix_core_expression(model, raw, 3)
    add_source_lags(model, raw)
    horizon_guard = len(model.variables)
    result = add_choice_cut(model, raw, horizon, {}, proof, prefix_work=prefix)
    units = result["optional_budget_in_units"]
    add_group_budgets(model, groups, units, horizon_guard)
    report = {
        "source_sha256": head["source_sha256"],
        "horizon": horizon,
        "startup": rows,
        "core_lanes": result["core_lanes"],
        "middle_capacity": result["middle_capacity"],
        "drain_credit_upper": result["max_credit"],
        "charged_literals": len(proof["optional"]),
        "charged_literals_sha256": old["charged_literals_sha256"],
        "previous_optional_lane_budget": old["middle_optional_lane_budget"],
        "optional_lane_budget": optional_lane_budget(proof),
        "optional_count_upper": units,
        "groups": group_summary(model, groups, units),
        "fixed_original_hint": check_hint(model, 1),
    }
    return model, report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--horizon", type=int, required=True)
    p.add_argument("--budget", type=float, default=3)
    p.add_argument("--write-model", type=Path)
    args = p.parse_args()
    model, result = strengthen(read_model(args.source), args.horizon, args.budget)
    if args.write_model:
        with args.write_model.open("xb") as stream:
            stream.write(model.SerializeToString())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
