"""Expose first-issue startup service bounds directly on the full native choices."""

import argparse
from hashlib import sha256
from itertools import combinations, product
import gzip
import json
import math
from pathlib import Path

from ortools.sat import cp_model_pb2
from endpoint import read_model, require
from exact_terminal_shifts import audit
from first_issue_service import measure
from global_service import geometry
from optimizer import MAX, linear
from priced_service import drain_frontier
from terminal_lane_ancestry import audit_ancestry

HERE = Path(__file__).parent


def price_bounds(prices, heads, scalar_work, vector_work):
    a, v = prices
    capacity = 12 * a + 6 * v
    denom = math.gcd(capacity, abs(v - 8 * a), v)
    tail = max(a * alu + v * valu for valu, alu in drain_frontier().items())
    gross = a * scalar_work + v * vector_work + 7 * capacity - tail
    # Before rounding the left side is an integer multiple of denom in each
    # fixed mode. Interpolate the two integer right sides exactly with the bit.
    rounded = [-(-(gross - head) // denom) for head in heads]
    return [capacity // denom, (v - 8 * a) // denom, -v // denom, rounded[0] - rounded[1], rounded[0]]


def allowed(row, m, s, k, b):
    rm, rs, rk, rb, rhs = row
    return rm * m + rs * s + rk * k + rb * b >= rhs


def covering_prices(candidates):
    # Choose the fewest rows that exclude all newly inconsistent (S,K,first mode)
    # combinations in this diagnostic slice. Each individual row is valid at every M.
    # Include K=1 in the screen to avoid relying on separate Boolean parity deductions.
    cases = [(882, s, k, b) for k, b in product(range(6), range(2)) for s in range(905 + k, min(915, 919 - k) + 1)]
    rejected = {p: {c for c in cases if not allowed(row, *c)} for p, row in candidates.items()}
    all_rejected = set().union(*rejected.values())
    for n in range(len(candidates) + 1):
        for selected in combinations(candidates, n):
            if set().union(*(rejected[p] for p in selected)) == all_rejected:
                return selected, sorted(all_rejected)
    raise ValueError("incomplete price cover")


def build(raw, joint, scalar, budget):
    source = cp_model_pb2.CpModelProto.FromString(raw)

    def checked(data, receipt):
        report = json.loads((HERE / receipt).read_bytes())
        require(
            sha256(raw).hexdigest() == report["source_sha256"]
            and sha256(data).hexdigest() == report["candidate_sha256"],
            "unexpected original or priced parent",
        )
        return cp_model_pb2.CpModelProto.FromString(data)

    control = checked(joint, "priced-service-receipt.json")
    scalar_parent = checked(scalar, "scalar-service-receipt.json")
    require(
        control.constraints[-1].name == "relative_scalar_vector_service"
        and scalar_parent.constraints[-1].name == "relative_scalar_service",
        "unexpected source row",
    )
    control.constraints.add().CopyFrom(scalar_parent.constraints[-1])
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(control)
    goal, shifts, optional, _, vbase = geometry(raw)
    choices, abase, _ = audit(source, goal, shifts)
    audit_ancestry(source, goal, choices)
    opening = measure(raw, budget)
    bit = opening["source_bit"]
    heads = {}
    for r in opening["cases"]:
        heads.setdefault(tuple(r["prices"]), {})[r["shifted"]] = r["maximum"]
    rows = {p: price_bounds(p, [by_bit[0], by_bit[1]], abase, vbase) for p, by_bit in heads.items()}
    chosen, rejected = covering_prices(rows)
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    for price in chosen:
        rm, rs, rk, rb, rhs = rows[price]
        terms = [(goal, rm), (shifts, rs), (bit, rb), *((i, rk) for i in sorted(optional))]
        terms = [(i, k) for i, k in terms if k]
        linear(model, f"first_issue_service_{price[0]}_{price[1]}", terms, rhs, MAX)
        require(sum(k * hint[i] for i, k in terms) >= rhs, "original hint violates row")
    return (
        control,
        model,
        dict(
            source_sha256=opening["source_sha256"],
            startup=opening,
            baseline_sha256=sha256(control.SerializeToString(deterministic=True)).hexdigest(),
            candidate_sha256=sha256(model.SerializeToString(deterministic=True)).hexdigest(),
            selected_prices=chosen,
            rows=[{"price": p, "coeffs_and_rhs": r} for p, r in rows.items()],
            rejected_count=len(rejected),
            rejected=rejected,
        ),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "joint", "scalar", "output"):
        p.add_argument(arg, type=Path)
    p.add_argument("--budget", type=float, default=4)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--probe", type=float, help="paired full-model root budget for each initial mode")
    mode.add_argument("--compare", type=float, help="paired deterministic budget with the native objective and hint")
    mode.add_argument("--model-only", action="store_true", help="export the strengthened optimizer as binary protobuf")
    args = p.parse_args()
    require(math.isfinite(args.budget) and args.budget > 0, "expected a positive deterministic budget")
    if args.probe is not None:
        require(math.isfinite(args.probe) and args.probe > 0, "expected a positive root budget")
    if args.compare is not None:
        require(math.isfinite(args.compare) and args.compare > 0, "expected a positive objective budget")
    left, right, r = build(read_model(args.source), read_model(args.joint), read_model(args.scalar), args.budget)
    if args.model_only:
        with args.output.open("xb") as stream:
            stream.write(right.SerializeToString(deterministic=True))
        return
    if args.probe is not None:
        from cpsat_lab import compare_models

        r["root"] = []
        for b in (0, 1):
            comparison = compare_models(
                left,
                right,
                stage="root",
                deterministic_budget=args.probe,
                fix={"makespan": 882, r["startup"]["name"]: b},
                project="total_shifted_ops",
                retain_domains=True,
            )
            r["root"].append(comparison.report | {"domains": comparison.domains})
    if args.compare is not None:
        from cpsat_lab import compare_proof_effort

        r = compare_proof_effort(left, right, deterministic_budget=args.compare)
    opener = gzip.open if args.output.suffix == ".gz" else open
    with opener(args.output, "xt") as f:
        json.dump(r, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
