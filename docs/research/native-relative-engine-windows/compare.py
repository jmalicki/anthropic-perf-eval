"""Measure a source-bound coupling of the relative FLOW tail and startup option budget."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import comb
from pathlib import Path

from cpsat_lab import compare_models, compare_proof_effort
from ortools.sat import cp_model_pb2 as pb

from audit import append_capacity, coefficients, issue_windows, read_temporal, task_list
from choice_groups import choice_groups
from endpoint import read_model, require
from optimizer import MAX, MIN, linear, new_var
from prefix_compare import check_hint
import startup_compare

STUDY = Path(startup_compare.__file__).resolve().parent
HORIZON = 882


def count_variable(model, terms, name):
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    value = sum(hint[i] for i in terms) if all(i in hint for i in terms) else None
    variable = new_var(model, name, 0, len(terms), value)
    linear(model, "define_" + name, [(variable, 1), *((i, -1) for i in sorted(terms))], 0, 0)
    return variable


def build(raw):
    source = pb.CpModelProto.FromString(raw)
    archived = json.loads((STUDY / "choice-compare-receipt.json").read_text())
    startup_receipt = json.loads((STUDY / "startup-compare-receipt.json").read_text())
    _, base, startup = startup_compare.compare_models(raw, archived)
    startup_digest = sha256(base.SerializeToString(deterministic=True)).hexdigest()
    require(startup_digest == startup_receipt["unrestricted"]["candidate"]["sha256"], "startup baseline digest differs")
    require(startup["source_sha256"] == sha256(raw).hexdigest(), "relative and startup proof sources differ")
    require(startup["optional_count_upper"] == 5, "expected at most five startup options")
    guard = startup["guard"]["index"]
    startup_compare.check_guard(base, guard, source.objective.vars[0])
    release, tail, _, _, guarded, alternatives, _ = read_temporal(source, True)
    events = issue_windows(task_list(source), len(source.variables), release, tail, guarded, alternatives)["cumul_flow"]
    offset, coeff = coefficients(events, 0, 11)
    require(
        len(events) == 882
        and sum(task[0] == "cumul_flow" for task in task_list(source)) == len(events)
        and all(event.tail >= 11 for event in events),
        "FLOW tail does not cover the full resource",
    )
    flow_constants = {i for i, k in coeff.items() if k == 1}
    consumers = {i for i, k in coeff.items() if k == -1}
    require(offset == 849 and len(flow_constants) == 33 and len(consumers) == 256, "unexpected FLOW arithmetic")
    groups = choice_groups(
        source,
        {i: 8 for i, v in enumerate(source.variables) if i in consumers or v.name.startswith("cse_sub_active_")},
    )
    require(consumers == set().union(*groups.values()), "FLOW choices differ from producer consumers")
    sizes = Counter(map(len, groups.values()))
    require(sizes == {1: 64, 64: 3}, "unexpected producer grouping")
    producers = set(groups)
    large = {i for i in groups if len(groups[i]) > 1}
    names = ("flow_constants", "fma_selects", "active_subtracts", "active_large_groups")
    ids = tuple(
        count_variable(base, group, name)
        for group, name in zip((flow_constants, consumers, producers, large), names, strict=True)
    )
    candidate = pb.CpModelProto()
    candidate.CopyFrom(base)
    append_capacity(candidate, "cumul_flow", 0, 11, offset, coeff)
    k, f, c, g = ids
    linear(candidate, "guarded_flow_constants_at_most_27", [(k, 1)], MIN, 27, guard)
    hint = dict(zip(candidate.solution_hint.vars, candidate.solution_hint.values, strict=True))
    equality = new_var(candidate, "flow_constants_equal_27", 0, 1, hint[k] == 27 if k in hint else None)
    linear(candidate, "flow_constants_equal_boundary", [(k, 1)], 27, 27, equality)
    row = candidate.constraints.add(name="flow_constants_elsewhere", enforcement_literal=[~equality]).linear
    row.vars.append(k)
    row.coeffs.append(1)
    row.domain.extend((MIN, 26, 28, MAX))
    for index, value in ((f, 4), (c, 1), (g, 1)):
        row = candidate.constraints.add(
            name="guarded_flow_choice_equality", enforcement_literal=[guard, equality]
        ).linear
        row.vars.append(index)
        row.coeffs.append(1)
        row.domain.extend((value, value))
    require(849 + 27 - 4 == HORIZON - 10, "unexpected boundary arithmetic")
    return (
        base,
        candidate,
        {
            "source_sha256": sha256(raw).hexdigest(),
            "startup_baseline_sha256": startup_digest,
            "counted_variables": list(names),
            "scope_horizon": HORIZON,
            "choice_count_pairs_before": 34 * 5,
            "choice_count_pairs_after_upper": sum(f + 24 for f in range(5)),
            "capacity_excludes_at_least": 40,
            "highest_allowed_flow_constant_count": 27,
            "boundary_four_consumer_sets": len(large) * comb(64, 4),
            "boundary_producers": [source.variables[i].name for i in sorted(large)],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--root-budget", type=float, default=4)
    args = parser.parse_args()
    baseline, candidate, summary = build(read_model(args.model))
    summary["hint_check"] = {"baseline": check_hint(baseline, 1), "candidate": check_hint(candidate, 1)}
    print(json.dumps({"construction": summary}), flush=True)
    for fix in ({}, {"flow_constants": 27}):
        result = compare_models(
            baseline,
            candidate,
            project=summary["counted_variables"],
            fix=fix,
            upper={"makespan": HORIZON},
            stage="root",
            deterministic_budget=args.root_budget,
            retain_domains=True,
        )
        print(json.dumps({"root_fix": fix, "report": result.report, "domains": result.domains}), flush=True)
    print(
        json.dumps({"unrestricted": compare_proof_effort(baseline, candidate, deterministic_budget=args.budget)}),
        flush=True,
    )


if __name__ == "__main__":
    main()
