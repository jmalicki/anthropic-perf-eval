"""Charge both original and offered FMA vector issues with checked middle membership."""

import gzip
import hashlib
import importlib.util
import json
from collections import Counter
from pathlib import Path
from ortools.sat import cp_model_pb2
from endpoint import WEIGHT, require, resource_issues, tighten
from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from global_service import relative_bounds
from optimizer import MAX, linear
from scripts.research.cpsat_schedule_crossover import hint_values

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("expanded_floor_check", ROOT / "expanded_floor.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def main():
    raw = gzip.decompress((ROOT / "model.pb.gz").read_bytes())
    base, proof = check.build(raw, json.loads((ROOT / "launch.json").read_bytes()))
    require(
        json.loads(json.dumps(proof)) == json.loads((ROOT / "proof.json").read_bytes()), "floor proof receipt mismatch"
    )
    require(hashlib.sha256(base).hexdigest() == proof["candidate_sha256"], "base mismatch")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    p = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(p, booleans)
    _, _, ab, _, _, ac = tighten(p)
    abs_issues = resource_issues(p, ab, ac)
    goal = p.objective.vars[0]
    high, rb, _, _, rc = relative_bounds(p, goal)
    rel = issues_with_consumer_deadlines(p, booleans, rb, rc)
    require(
        len(abs_issues) == len(rel)
        and all(
            (x.interval, x.start, x.guard) == (y.interval, y.start, y.guard)
            for x, y in zip(abs_issues, rel, strict=True)
        ),
        "issue mapping changed",
    )
    charges = Counter()
    for x in abs_issues:
        if x.resource in WEIGHT and x.guard is not None:
            charges[x.guard] += WEIGHT[x.resource]
    switch = {i for i in charges if i >= 0 and charges[i] > 0 and charges[i] == charges[~i]}
    onehots = [tuple(row.exactly_one.literals) for row in original.constraints if row.HasField("exactly_one")]
    require(
        len(onehots) == 124 and all(len(row) == 2 and all(i >= 0 and i in booleans for i in row) for row in onehots),
        "unsupported alternatives",
    )
    all_lits = [g for row in onehots for g in row]
    require(len(set(all_lits)) == len(all_lits), "reused alternative literal")
    group = {lit: i for i, row in enumerate(onehots) for lit in row}
    new = [
        (a, b)
        for a, b in zip(abs_issues, rel, strict=True)
        if a.resource in WEIGHT and a.guard is not None and max(a.guard, ~a.guard) not in switch and a.guard in group
    ]
    require(
        len(new) == 124
        and all(a.resource == "cumul_valu" for a, _ in new)
        and len({a.guard for a, _ in new}) == 124
        and len({group[a.guard] for a, _ in new}) == 124,
        "new optional issue set changed",
    )
    # The shared setup may be in the head, but every new FMA activates it
    # and starts at least one tick later. Check these source implications.
    setup = next(i for i, v in enumerate(original.variables) if v.name == "alt_present_12028")
    setup_clock = next(i for i, v in enumerate(original.variables) if v.name == "c12028")
    clauses = {
        frozenset(row.bool_or.literals)
        for row in original.constraints
        if row.HasField("bool_or") and not row.enforcement_literal
    }
    edges = {
        (tuple(row.linear.vars), tuple(row.linear.coeffs), tuple(row.linear.domain), frozenset(row.enforcement_literal))
        for row in original.constraints
        if row.HasField("linear") and len(row.linear.vars) == 2
    }
    require(
        all(frozenset((~a.guard, setup)) in clauses for a, _ in new),
        "new FMA does not imply common setup",
    )
    require(
        all(((a.start, setup_clock), (1, -1), (1, MAX), frozenset((a.guard, setup))) in edges for a, _ in new),
        "new FMA setup precedence changed",
    )
    old = [
        (a, b)
        for a, b in zip(abs_issues, rel, strict=True)
        if a.resource == "cumul_valu"
        and a.guard is not None
        and a.guard >= 0
        and p.variables[a.guard].name.startswith(("select_choice_", "cse_sub_active_"))
    ]
    require(len(old) == 323 and len({a.guard for a, _ in old}) == 323, "existing optional issue set changed")
    require(all(max(a.guard, ~a.guard) not in switch for a, _ in old), "counted an existing core issue twice")
    require(all(a.release >= 3 and high - b.deadline >= 4 for a, b in new + old), "optional work may enter endpoint")
    oldbits = {a.guard for a, _ in old}
    consumers = {i for i in oldbits if p.variables[i].name.startswith("select_choice_")}
    producers = {i for i in oldbits if p.variables[i].name.startswith("cse_sub_active_")}
    require(len(consumers) == 256 and len(producers) == 67, "existing FMA producer set changed")
    arms = {}
    for row in p.constraints:
        if len(row.enforcement_literal) != 1 or not row.HasField("linear"):
            continue
        g = row.enforcement_literal[0]
        if max(g, ~g) not in producers:
            continue
        expr = row.linear
        if not expr.vars or not set(expr.vars) <= consumers:
            continue
        require(
            g not in arms and set(expr.coeffs) == {1} and len(set(expr.vars)) == len(expr.vars),
            "unsupported producer row",
        )
        require(list(expr.domain) == ([1, MAX] if g >= 0 else [0, 0]), "producer activation changed")
        arms[g] = tuple(sorted(expr.vars))
    require(all(g in arms and ~g in arms and arms[g] == arms[~g] for g in producers), "incomplete producer arms")
    require(Counter(v for g in producers for v in arms[g]) == Counter(consumers), "consumer partition changed")
    bits = sorted(oldbits | {a.guard for a, _ in new})
    require(len(bits) == 447, "duplicate optional bits")
    q = cp_model_pb2.CpModelProto.FromString(base)
    linear(q, "expanded_all_fma_service", [(goal, 60), *((i, -8) for i in bits)], 52850, MAX)
    values = hint_values(q)
    check.verify_with_exactly_one(q, values)
    data = q.SerializeToString(deterministic=True)
    report = {
        "source_sha256": check.SOURCE,
        "base_candidate_sha256": hashlib.sha256(base).hexdigest(),
        "candidate_sha256": hashlib.sha256(data).hexdigest(),
        "old_select_fma_guards": len(consumers),
        "old_sub_producer_guards": len(producers),
        "new_fma_guards": len(new),
        "all_guard_indices": bits,
        "minimum_release": min(a.release for a, b in old + new),
        "minimum_relative_tail": min(high - b.deadline for a, b in old + new),
        "producer_group_sizes": dict(Counter(len(arms[g]) for g in producers)),
        "arithmetic_rhs": 52850,
        "formula": "60*M - 8*sum(447 optional bits) >= 52850",
        "at_most_881": "old FMA and SUB all false; at most one new FMA",
        "hint_makespan": values[goal],
        "hint_replayed": True,
    }
    require(
        json.loads(json.dumps(report)) == json.loads((ROOT / "combined-proof.json").read_bytes()),
        "mode proof receipt mismatch",
    )
    print("Source-bound 447-guard inequality and original hint checked")


if __name__ == "__main__":
    main()
