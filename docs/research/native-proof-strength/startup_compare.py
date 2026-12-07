"""Compare the guarded startup refinement with the archived unrestricted choice-lag model."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_compare import build
from choice_groups import add_group_budgets, choice_groups, group_summary
from choice_lags import add_optional_budget, optional_lane_budget
from cpsat_lab import compare_proof_effort
from endpoint import read_model, require
from optimizer import MAX, MIN, linear
from prefix_compare import check_hint
from startup_choices import launch_bounds

HORIZON = 882
WIDTH = 3


def unique_variable(model, name):
    matches = [i for i, var in enumerate(model.variables) if var.name == name]
    require(len(matches) == 1, f"expected one existing variable named {name}")
    return matches[0]


def check_guard(model, guard, objective):
    require(list(model.variables[guard].domain) == [0, 1], "makespan guard must be Boolean")
    links = {
        tuple(row.enforcement_literal): tuple(row.linear.domain)
        for row in model.constraints
        if row.HasField("linear")
        and list(row.linear.vars) == [objective]
        and list(row.linear.coeffs) == [1]
        and row.name in ("short_schedule", "long_schedule")
    }
    require(
        links.get((guard,)) == (MIN, HORIZON) and links.get((~guard,)) == (HORIZON + 1, MAX),
        "expected existing guard equivalent to the makespan cutoff",
    )


def compare_models(raw, archived):
    digest = sha256(raw).hexdigest()
    _, baseline, proof, construction = build(raw, cutoff=HORIZON)
    baseline_digest = sha256(baseline.SerializeToString(deterministic=True)).hexdigest()
    require(baseline_digest == archived["unrestricted"]["candidate"]["sha256"], "archived choice-lag baseline differs")
    require(
        digest == archived["construction"]["source_sha256"] == construction["source_sha256"] == proof["source_sha256"]
        and proof["horizon"] == HORIZON,
        "startup and middle proofs must use the same capped source",
    )
    require(construction["prefix_expression"]["width"] == WIDTH, "expected existing three-tick prefix")
    require(len(proof["optional"]) == 323 and optional_lane_budget(proof) == 53, "unexpected prior middle certificate")

    rows = list(launch_bounds(raw, HORIZON, WIDTH, 3))
    require(
        [row["width"] for row in rows] == [1, 2, 3]
        and all(row["source_sha256"] == digest and row["horizon"] == HORIZON for row in rows),
        "unexpected startup proof source or width",
    )
    head = rows[-1]
    require(head["upper"] == 74 and head["upper"] < proof["head"]["upper"], "expected startup bound of 74")
    refined = proof | {"head": head}
    lane_budget = optional_lane_budget(refined)
    require(lane_budget == 43, "unexpected refined work budget")

    source = cp_model_pb2.CpModelProto.FromString(raw)
    groups = choice_groups(source, proof["optional"])
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(baseline)
    guard = unique_variable(candidate, f"makespan_le_{HORIZON}")
    prefix = unique_variable(candidate, f"prefix_core_work_{WIDTH}")
    check_guard(candidate, guard, proof["objective"])
    baseline_rows = len(baseline.constraints)
    linear(candidate, "verified_startup_core_upper", [(prefix, 1)], 0, head["upper"], guard)
    unit, count_budget = add_optional_budget(candidate, refined["optional"], lane_budget, guard)
    require((unit, count_budget) == (8, 5), "expected at most five charged options")
    add_group_budgets(candidate, groups, count_budget, guard)

    return (
        baseline,
        candidate,
        {
            "source_sha256": digest,
            "baseline_sha256": baseline_digest,
            "guard": {"name": candidate.variables[guard].name, "index": guard},
            "prefix_work": {"name": candidate.variables[prefix].name, "index": prefix},
            "startup": rows,
            "optional_lane_unit": unit,
            "optional_lane_budget": lane_budget,
            "optional_count_upper": count_budget,
            "charged_literals": len(refined["optional"]),
            "groups": group_summary(source, groups, count_budget),
            "baseline_rows": baseline_rows,
            "candidate_rows": len(candidate.constraints),
            "variables": len(candidate.variables),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    archived = json.loads(Path(__file__).with_name("choice-compare-receipt.json").read_text())
    baseline, candidate, construction = compare_models(read_model(args.source), archived)
    construction["hint_check"] = {
        "baseline": check_hint(baseline, 1),
        "candidate": check_hint(candidate, 1),
    }
    require(all(row["makespan"] == 883 for row in construction["hint_check"].values()), "expected the 883 hint")
    print(json.dumps({"construction": construction}), flush=True)
    print(
        json.dumps({"unrestricted": compare_proof_effort(baseline, candidate, deterministic_budget=args.budget)}),
        flush=True,
    )


if __name__ == "__main__":
    main()
