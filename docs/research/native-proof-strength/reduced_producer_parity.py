"""Measure producer parity on the real h10/b32/r3 compiler export."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from cpsat_lab import compare_models, compare_proof_effort
from cpsat_lab._model import validate_budget
from choice_groups import choice_groups
from endpoint import read_model, require
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear
from prefix import task_list

SOURCE_SHA = "bf81aeb99714e6f6367d2ba326a7f83079e3b78beff29257b252249983a6f05b"
ROOT = Path(__file__).resolve().parent.parent


def variable(model, name, upper, hint):
    require(all(v.name != name for v in model.variables), "duplicate variable name")
    index = len(model.variables)
    model.variables.add(name=name, domain=[0, upper])
    model.solution_hint.vars.append(index)
    model.solution_hint.values.append(hint)
    return index


def verify_selector_lift(groups):
    """Enumerate the actual selector subsystem, independent of scheduling."""
    consumers = sorted({i for members in groups.values() for i in members})
    require(len(consumers) <= 20, "selector enumeration unexpectedly large")
    position = {v: i for i, v in enumerate(consumers)}
    fanouts = [tuple(position[v] for v in sorted(members)) for _, members in sorted(groups.items())]
    largest = max(map(len, fanouts))
    for mask in range(1 << len(consumers)):
        selected = [sum((mask >> i) & 1 for i in members) for members in fanouts]
        b = sum(count > 0 and len(members) > 1 for count, members in zip(selected, fanouts, strict=True))
        t = sum(count > 0 and len(members) == 1 for count, members in zip(selected, fanouts, strict=True))
        k = sum(selected) + b + t
        q, odd = divmod(k, 2)
        require(b + t <= q and odd <= b and t + odd <= q and k <= (largest + 1) * b + 2 * t, "invalid parity lift")
    return 1 << len(consumers)


def build():
    raw = read_model(ROOT / "reduced-choice-clock/source.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE_SHA, "source digest mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    require(
        len(source.objective.vars) == 1
        and list(source.objective.coeffs) == [1]
        and source.objective.scaling_factor == 1
        and source.objective.offset == 0
        and not source.objective.domain
        and source.variables[source.objective.vars[0]].name == "makespan",
        "unexpected original objective",
    )
    values = hint_values(source)
    require(not replay(source, values)["violations"], "source hint does not replay")
    jobs = [g for engine, _, g in task_list(source) if engine == "cumul_valu" and g is not None and g >= 0]
    require(
        len(jobs) == len(set(jobs)) and all(list(source.variables[i].domain) == [0, 1] for i in jobs),
        "unexpected optional issues",
    )
    groups = choice_groups(source, dict.fromkeys(jobs, 8))
    consumers = {i for members in groups.values() for i in members}
    require(set(groups).isdisjoint(consumers) and set(groups) | consumers == set(jobs), "not a partition")
    require(all(source.variables[i].name.startswith("select_choice_") for i in consumers), "unexpected consumers")
    require(all(source.variables[i].name.startswith("cse_sub_active_") for i in groups), "unexpected producers")
    histogram = Counter(len(v) for v in groups.values())
    require(histogram == {4: 3, 1: 4}, "unexpected graph fanout")
    selector_cases = verify_selector_lift(groups)
    large = sorted(g for g, members in groups.items() if len(members) > 1)
    singleton = sorted(g for g, members in groups.items() if len(members) == 1)
    cost = sorted(jobs)
    baseline = cp_model_pb2.CpModelProto.FromString(raw)
    indices = {}
    for name, ids in (("pp_K", cost), ("pp_B", large), ("pp_T", singleton), ("pp_P", sorted(groups))):
        index = variable(baseline, name, len(ids), sum(values[i] for i in ids))
        linear(baseline, "define_" + name, [(index, 1), *((i, -1) for i in ids)], 0, 0)
        indices[name] = index
    k, b, t, p = (indices[x] for x in ("pp_K", "pp_B", "pp_T", "pp_P"))
    candidate = cp_model_pb2.CpModelProto.FromString(baseline.SerializeToString(deterministic=True))
    actual = sum(values[i] for i in cost)
    q = variable(candidate, "pp_Q", len(cost) // 2, actual // 2)
    odd = variable(candidate, "pp_O", 1, actual % 2)
    linear(candidate, "pp_cost_divmod", [(k, 1), (q, -2), (odd, -1)], 0, 0)
    linear(candidate, "pp_one_pair_per_producer", [(p, 1), (q, -1)], MIN, 0)
    linear(candidate, "pp_odd_needs_large", [(odd, 1), (b, -1)], MIN, 0)
    linear(candidate, "pp_odd_reserves_pair", [(t, 1), (odd, 1), (q, -1)], MIN, 0)
    largest = max(map(len, groups.values()))
    linear(candidate, "pp_group_supply", [(k, 1), (b, -(largest + 1)), (t, -2)], MIN, 0)
    for proto in (baseline, candidate):
        require(proto.objective == source.objective, "source objective changed")
        require(list(proto.variables[: len(source.variables)]) == list(source.variables), "source variables changed")
        require(list(proto.constraints[: len(source.constraints)]) == list(source.constraints), "source rows changed")
        require(
            list(proto.solution_hint.vars[: len(source.solution_hint.vars)]) == list(source.solution_hint.vars),
            "source hint indices changed",
        )
        require(
            list(proto.solution_hint.values[: len(source.solution_hint.values)]) == list(source.solution_hint.values),
            "source hint values changed",
        )
        require(not replay(proto, hint_values(proto))["violations"], "hint fails model")
    return (
        raw,
        baseline,
        candidate,
        {
            "source_sha256": SOURCE_SHA,
            "source_variables": len(source.variables),
            "source_constraints": len(source.constraints),
            "original_makespan_domain": list(source.variables[source.objective.vars[0]].domain),
            "original_hint_makespan": values[source.objective.vars[0]],
            "fanout_histogram": dict(histogram),
            "producer_names": [source.variables[g].name for g in sorted(groups)],
            "singleton_consumers": [source.variables[next(iter(groups[g]))].name for g in singleton],
            "consumer_count": len(consumers),
            "selector_cases_checked": selector_cases,
            "cost_issue_count": len(cost),
            "max_group_size": largest,
            "baseline_sha256": sha256(baseline.SerializeToString(deterministic=True)).hexdigest(),
            "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
            "source_hint_valid": True,
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    validate_budget(args.budget)
    args.out.mkdir(parents=True, exist_ok=False)
    raw, baseline, candidate, audit = build()
    print(json.dumps({"audit": audit}), flush=True)
    original_control = compare_proof_effort(raw, baseline, deterministic_budget=args.budget)
    print(json.dumps({"original_control": original_control}), flush=True)
    optimization = compare_proof_effort(baseline, candidate, deterministic_budget=args.budget)
    print(json.dumps({"optimization": optimization}), flush=True)
    root = compare_models(
        baseline,
        candidate,
        stage="root",
        project=["pp_[KBTP]", "cse_sub_active_[3-6]", "select_choice_(149|152|155|158)"],
        fix={"pp_K": 3},
        deterministic_budget=args.budget,
        retain_domains=True,
    )
    result = {
        "audit": audit,
        "original_control": original_control,
        "optimization": optimization,
        "root_query": root.report,
        "root_domains": root.domains,
    }
    print(json.dumps({"root_query": root.report, "root_domains": root.domains}), flush=True)
    with (args.out / "receipt.json").open("x") as f:
        json.dump(result, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
