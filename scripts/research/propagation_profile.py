"""Compare projected domains of two exported feasibility models under the same partial assignment."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
import math
from pathlib import Path
import re

from scripts.research.cpsat_proto_ops import to_solver_model


def cardinality(domain):
    return sum(hi - lo + 1 for lo, hi in zip(domain[::2], domain[1::2], strict=True))


def intersection_size(left, right):
    i = j = total = 0
    while i < len(left) and j < len(right):
        total += max(0, min(left[i + 1], right[j + 1]) - max(left[i], right[j]) + 1)
        if left[i + 1] < right[j + 1]:
            i += 2
        else:
            j += 2
    return total


def compare(before, after):
    if not before or before.keys() != after.keys():
        raise ValueError("the projection must select the same nonempty set of unique variable names")
    labels = {(False, False): "equal", (True, False): "tighter", (False, True): "wider", (True, True): "mixed"}
    relations = Counter()
    removed = added = original = surviving = 0
    changes = []
    newly_fixed = released = 0
    for name, left in before.items():
        right = after[name]
        a, b = cardinality(left), cardinality(right)
        common = intersection_size(left, right)
        lost, gained = a - common, b - common
        relation = labels[bool(lost), bool(gained)]
        relations[relation] += 1
        removed += lost
        added += gained
        original += a
        surviving += b
        newly_fixed += a > 1 and b == 1
        released += a == 1 and b > 1
        if lost or gained:
            changes.append((lost + gained, name))
    return {
        "variables": len(before),
        "relations": dict(relations),
        "baseline_values": original,
        "candidate_values": surviving,
        "removed_values": removed,
        "added_values": added,
        "newly_fixed": newly_fixed,
        "released": released,
        "examples": [
            {"name": name, "baseline": before[name], "candidate": after[name]}
            for _, name in sorted(changes, key=lambda item: (-item[0], item[1]))[:5]
        ],
    }


def profile(path, patterns, fixes, upper, stage, budget):
    import ortools
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    data = path.read_bytes()
    proto = cp_model_pb2.CpModelProto.FromString(data)
    if proto.HasField("floating_point_objective") or proto.objective.domain:
        raise ValueError("export an explicit feasibility model preserving any objective domain first")
    proto.ClearField("objective")
    proto.ClearField("solution_hint")
    names = {}
    projected = {pattern: {} for pattern in patterns}
    for index, var in enumerate(proto.variables):
        keys = [pattern for pattern in patterns if re.fullmatch(pattern, var.name)]
        if keys or var.name in fixes or var.name in upper:
            if not var.name or var.name in names:
                raise ValueError(f"ambiguous projected or fixed variable name: {var.name!r}")
            names[var.name] = index
        for key in keys:
            projected[key][var.name] = index
    for key, selected in projected.items():
        if not selected:
            raise ValueError(f"empty projection {key!r}")
    bounds = [(name, value, value) for name, value in fixes.items()]
    bounds.extend((name, cp_model.INT_MIN, value) for name, value in upper.items())
    for name, lower, limit in bounds:
        if name not in names:
            raise ValueError(f"unknown probe variable {name!r}")
        row = proto.constraints.add().linear
        row.vars.append(names[name])
        row.coeffs.append(1)
        row.domain.extend([lower, limit])

    model = to_solver_model(proto)
    error = model.validate()
    if error:
        raise ValueError(error)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.keep_all_feasible_solutions_in_presolve = True
    p.fill_tightened_domains_in_response = True
    p.cp_model_probing_level = 0
    p.symmetry_level = 0
    p.max_deterministic_time = budget
    p.stop_after_presolve = stage == "presolve"
    p.stop_after_root_propagation = stage == "root"
    status = solver.status_name(solver.solve(model))
    res = solver.response_proto
    if status == "MODEL_INVALID":
        raise ValueError(res.solution_info)
    summary = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "ortools_version": ortools.__version__,
        "status": status,
        "deterministic_time": res.deterministic_time,
        "budget_reached": res.deterministic_time >= budget,
        "branches": res.num_branches,
        "integer_propagations": res.num_integer_propagations,
        "lp_iterations": res.num_lp_iterations,
        "parameters": str(p),
    }
    raw = {
        pattern: {name: list(proto.variables[i].domain) for name, i in indices.items()}
        for pattern, indices in projected.items()
    }
    if status == "INFEASIBLE" or len(res.tightened_variables) != len(proto.variables):
        return summary, raw, {}
    tightened = {}
    for pattern, indices in projected.items():
        tightened[pattern] = {}
        for name, i in indices.items():
            var = res.tightened_variables[i]
            if var.name != name or not var.domain:
                raise ValueError(f"invalid returned domain for {name!r}")
            domain = list(var.domain)
            if intersection_size(raw[pattern][name], domain) != cardinality(domain):
                raise ValueError(f"reported domain escapes input domain for {name!r}")
            tightened[pattern][name] = domain
    return summary, raw, tightened


def assignments(items):
    result = {}
    for item in items:
        name, sep, value = item.rpartition("=")
        if not sep or not name or name in result:
            raise ValueError("use distinct NAME=VALUE assignments for each option")
        result[name] = int(value)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--project", action="append", required=True, help="full-match regex for a semantic variable family"
    )
    parser.add_argument("--fix", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument(
        "--upper",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="inclusive upper bound for a decision horizon or probe",
    )
    parser.add_argument("--stage", choices=("presolve", "root"), default="presolve")
    parser.add_argument("--details", type=Path, help="write all named domain intervals to JSON or .json.gz")
    parser.add_argument("--dtime", type=float, default=8)
    args = parser.parse_args()
    if not math.isfinite(args.dtime) or args.dtime <= 0:
        parser.error("--dtime must be finite and positive")
    try:
        fixes = assignments(args.fix)
        upper = assignments(args.upper)
    except ValueError as exc:
        parser.error(str(exc))
    result = {"stage": args.stage, "fixes": fixes, "upper": upper, "deterministic_budget_per_arm": args.dtime}
    outputs = []
    baseline_names = {}
    details = {}
    for label, path in (("baseline", args.baseline), ("candidate", args.candidate)):
        summary, raw, domains = profile(path, args.project, fixes, upper, args.stage, args.dtime)
        selected_names = {key: set(group) for key, group in raw.items()}
        if label == "baseline":
            baseline_names = selected_names
        elif selected_names != baseline_names:
            raise ValueError("the two inputs select different projected variable names")
        if domains:
            summary["within_arm"] = {key: compare(raw[key], domains[key]) for key in args.project}
        result[label] = summary
        outputs.append(domains)
        if args.details:
            details[label] = {"input_domains": raw, "reported_domains": domains}
    if all(outputs):
        result["between_arms"] = {key: compare(outputs[0][key], outputs[1][key]) for key in args.project}
    if args.details:
        opener = gzip.open if args.details.suffix == ".gz" else open
        with opener(args.details, "xt", encoding="utf-8") as stream:
            json.dump({"report": result, "domains": details}, stream, separators=(",", ":"))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
