"""Derive and measure reduced compiler terminal-owner short-shift credit."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from cpsat_lab import compare_models, compare_proof_effort
from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from drain import store_paths
from endpoint import WEIGHT, read_model, require, resource_issues
from global_service import relative_bounds
from joint_flow import hint_values, replay
from optimizer import MAX, linear
from prefix import task_list
from reduced_launch_vector_price import construct
from terminal_lane_ancestry import audit_ancestry

HERE = Path(__file__).resolve().parent
SOURCE = "bf81aeb99714e6f6367d2ba326a7f83079e3b78beff29257b252249983a6f05b"


def variable(model, name, lo, hi, hint):
    require(all(v.name != name for v in model.variables), "duplicate diagnostic variable")
    index = len(model.variables)
    model.variables.add(name=name, domain=[lo, hi])
    model.solution_hint.vars.append(index)
    model.solution_hint.values.append(hint)
    return index


def audit_roles(raw):
    require(sha256(raw).hexdigest() == SOURCE, "source digest mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    boolean = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, boolean)
    goal = next(i for i, v in enumerate(source.variables) if v.name == "makespan")
    end, bounds, ordinary, guarded, conditional = relative_bounds(model, goal)
    issues = resource_issues(source, bounds, conditional)
    charge = Counter()
    for issue in issues:
        if issue.guard is not None:
            charge[issue.guard] += WEIGHT.get(issue.resource, 0)
    core = [x for x in issues if x.resource in WEIGHT and (x.guard is None or charge[x.guard] == charge[~x.guard])]
    vector = [x for x in issues if x.resource == "cumul_valu"]
    require(len(vector) == 189, "vector issue census changed")
    require(
        all(x in core for x in vector if x.guard is None or x.guard < 0),
        "compulsory vector issue excluded from terminal audit",
    )
    require(all(x.deadline <= end - 2 for x in core), "core issue may occur in final tick")
    terminal = [x for x in core if x.deadline >= end - 3]
    stores = {x.start: x for x in issues if x.resource == "cumul_store"}
    require(
        len(stores) == 4 and all(x.guard is None and x.deadline < end for x in stores.values()),
        "unsupported store geometry",
    )
    (store_capacity,) = [c.cumulative.capacity.offset for c in source.constraints if c.name == "cumul_store"]
    require(store_capacity == 2, "unexpected store capacity")
    owner_paths = store_paths(terminal, stores.values(), ordinary, guarded, end)
    vec, alu = Counter(), Counter()
    for issue in terminal:
        require(
            len(owner_paths[issue.interval]) == 1 and issue.guard is not None, "unowned or mandatory terminal issue"
        )
        ((owner, lag),) = owner_paths[issue.interval].items()
        store = stores[owner]
        first = max(store.release, max(issue.release, end - 3) + lag)
        last = min(store.deadline, end - 1)
        for tick in range(first, last + 1):
            if issue.resource == "cumul_valu":
                require(issue.guard < 0, "unexpected vector guard")
                vec[owner, end - tick, ~issue.guard] += 1
            else:
                require(issue.guard >= 0, "unexpected ALU guard")
                alu[owner, end - tick, issue.guard] += 1
    require(len(terminal) == 108 and len(vec) == 16 and set(vec) == set(alu), "terminal mapping changed")
    require(all(vec[k] == 1 and alu[k] == 8 for k in vec), "vector/lane multiplicity mismatch")
    choices = sorted(vec)
    roles, checks = audit_ancestry(source, goal, choices)
    require(len(roles) == 4 and checks == 128 and set(roles) == set(stores), "owner role ancestry changed")
    short = sorted(role["flexible"] for role in roles.values())
    require(len(set(short)) == 4, "short roles not distinct")
    optional = [
        x
        for x in issues_with_consumer_deadlines(model, boolean, bounds, conditional)
        if x.resource == "cumul_valu" and x.guard is not None and x.guard >= 0
    ]
    require(
        len(optional) == 23 and all(x.deadline <= end - 4 for x in optional),
        "optional vector can enter terminal window",
    )
    cases = 0
    for dates in product(range(3), repeat=len(stores)):
        if dates.count(1) > store_capacity or dates.count(2) > store_capacity:
            continue
        for bits in product((0, 1), repeat=len(stores)):
            credit = sum(
                (3 if date == 1 else 1 if date == 2 else 0) - (bit if date in (1, 2) else 0)
                for date, bit in zip(dates, bits, strict=True)
            )
            require(credit <= 8 - sum(bits), "unconditional terminal credit failed")
            cases += 1
    return short, {
        "store_owners": [source.variables[i].name for i in sorted(roles)],
        "short_shift_names": [source.variables[i].name for i in short],
        "vector_issues": 12,
        "alu_lanes": 96,
        "owner_date_opportunities": len(choices),
        "ancestry_paths": checks,
        "capacity_role_cases": cases,
        "optional_vector_min_tail_distance": min(end - x.deadline for x in optional),
    }


def build():
    raw = read_model(HERE.parent / "reduced-choice-clock/source.pb.gz")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    receipt = json.loads((HERE / "reduced-launch-vector-price-receipt.json").read_text())
    base, launch = construct(raw, receipt["masks"])
    short, audit = audit_roles(raw)
    goal = next(i for i, v in enumerate(source.variables) if v.name == "makespan")
    shifts = next(i for i, v in enumerate(source.variables) if v.name == "total_shifted_ops")
    launch_bits = [next(i for i, v in enumerate(source.variables) if v.name == name) for name in launch["bit_names"]]
    optional = [g for engine, _, g in task_list(source) if engine == "cumul_valu" and g is not None and g >= 0]
    require(
        len(optional) == 23 and len(set(optional)) == 23 and set(short).isdisjoint(launch_bits),
        "choice accounting changed",
    )
    hint = hint_values(source)
    k = variable(base, "terminal_optional_count", 0, len(optional), sum(hint[i] for i in optional))
    linear(base, "terminal_define_optional_count", [(k, 1), *((i, -1) for i in optional)], 0, 0)
    t = variable(base, "terminal_short_count", 0, len(short), sum(hint[i] for i in short))
    linear(base, "terminal_define_short_count", [(t, 1), *((i, -1) for i in short)], 0, 0)
    value = (
        6 * hint[goal]
        + hint[shifts]
        - sum(hint[i] for i in optional)
        - sum(hint[i] for i in launch_bits)
        - sum(hint[i] for i in short)
    )
    lo = (
        6 * source.variables[goal].domain[0]
        + source.variables[shifts].domain[0]
        - len(optional)
        - len(launch_bits)
        - len(short)
    )
    hi = 6 * source.variables[goal].domain[-1] + source.variables[shifts].domain[-1]
    require(-10000 <= lo <= hi <= 10000, "diagnostic residual domain excludes a source assignment")
    residual = variable(base, "terminal_residual", -10000, 10000, value)
    linear(
        base,
        "terminal_define_residual",
        [(residual, 1), (goal, -6), (shifts, -1), (k, 1), (t, 1), *((i, 1) for i in launch_bits)],
        0,
        0,
    )
    candidate = cp_model_pb2.CpModelProto.FromString(base.SerializeToString(deterministic=True))
    rhs = launch["core_before_shifts"] + 7 * 6 - launch["prefix_max_plus_modes"] - 8
    require(rhs == 186, "unexpected derived RHS")
    linear(candidate, "terminal_owner_vector_service", [(residual, 1)], rhs, MAX)
    for proto in (base, candidate):
        require(proto.objective == source.objective, "original objective changed")
        require(list(proto.variables[: len(source.variables)]) == list(source.variables), "source variable changed")
        require(list(proto.constraints[: len(source.constraints)]) == list(source.constraints), "source row changed")
        require(not replay(proto, hint_values(proto))["violations"], "original hint fails")
    return (
        raw,
        base,
        candidate,
        audit
        | {
            "source_sha256": SOURCE,
            "launch_rhs": launch["rhs"],
            "terminal_rhs": rhs,
            "baseline_sha256": sha256(base.SerializeToString(deterministic=True)).hexdigest(),
            "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
            "source_hint_residual": value,
            "source_hint_makespan": hint[goal],
            "unrestricted_residual_interval": [lo, hi],
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    raw, base, candidate, audit = build()
    print(json.dumps({"audit": audit}), flush=True)
    root = compare_models(
        base,
        candidate,
        project=[
            "terminal_(optional_count|short_count|residual)",
            "makespan",
            "total_shifted_ops",
            "shift_(200|202|204|206)",
        ],
        stage="root",
        deterministic_budget=2,
        retain_domains=True,
    )
    print(json.dumps({"root": root.report, "domains": root.domains}), flush=True)
    optimization = compare_proof_effort(base, candidate, deterministic_budget=2)
    print(json.dumps({"optimization": optimization}), flush=True)
    with (args.out / "receipt.json").open("x") as f:
        json.dump(
            {"audit": audit, "root": root.report, "domains": root.domains, "optimization": optimization}, f, indent=2
        )
        f.write("\n")


if __name__ == "__main__":
    main()
