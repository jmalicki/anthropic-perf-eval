"""An all-horizon bound on native scalarization from priced startup and drain service."""

import argparse
from hashlib import sha256
from itertools import product
import json
import math
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import read_model, require
from exact_terminal_shifts import audit
from global_service import geometry
from optimizer import MAX, linear
from startup_scalar_vector_price import SHA, startup
from terminal_lane_ancestry import audit_ancestry

HERE = Path(__file__).parent


def drain_frontier():
    # c positions are available at the two final and two penultimate stores.
    # x positions are shifted. f of them feed a final store with a one-tick lag.
    # All other scalar candidates in this drain must issue on the earlier tick.
    maxima = {}
    for c, x, f, v in product(range(9), range(9), range(3), range(9)):
        if f > x or v + x > c:
            continue
        # With both flexible shifts selected, at least one final store must
        # have BOTH early siblings shifted or absent from the drain. Otherwise
        # a retained vector at M-3 forces every lane of both shifts to M-2.
        early_shifted = x - f
        missed_vectors = c - x - v
        if f == 2 and early_shifted + missed_vectors < 2:
            continue
        a = min(24, 8 * x, 12 + 8 * f)
        maxima[v] = max(maxima.get(v, 0), a)
    return maxima


def strengthen(raw, prior, budget):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    parent = json.loads((HERE / "global-service-certificate.json").read_bytes())
    require(
        sha256(raw).hexdigest() == SHA == parent["source_sha256"]
        and sha256(prior).hexdigest() == parent["candidate_sha256"],
        "unexpected source or two-row model",
    )
    goal, shifted, optional, _, vector_constant = geometry(raw)
    choices, fixed_alu, sizes = audit(source, goal, shifted)
    roles, paths = audit_ancestry(source, goal, choices)
    require(
        len(roles) == 32 and sizes == {"cumul_alu": 768, "cumul_valu": 96} and paths == 1024,
        "unexpected native drain geometry",
    )
    head = startup(raw, budget)
    require(
        head["status"] == "OPTIMAL" and head["upper"] == head["objective"] == int(head["objective"]),
        "expected exact startup bound",
    )
    frontier = drain_frontier()
    tail = max(4 * v + a for v, a in frontier.items())
    # (3239+8S) + 4(6177-S+K) compulsory scalar and all vector work.
    # A middle tick provides 12 + 4*6 units, and the endpoints occupy seven ticks.
    required = fixed_alu + 4 * vector_constant + 7 * 36 - int(head["upper"]) - tail
    rounded = (required + 3) // 4
    model = cp_model_pb2.CpModelProto.FromString(prior)
    terms = [(goal, 9), (shifted, -1), *((i, -1) for i in sorted(optional))]
    linear(model, "relative_scalar_vector_service", terms, rounded, MAX)
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    slack = sum(k * hint[i] for i, k in terms) - rounded
    require(slack >= 0, "native hint violates tilted service row")
    report = dict(
        source_sha256=SHA,
        parent_sha256=parent["candidate_sha256"],
        candidate_sha256=sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        variables=len(model.variables),
        constraints=len(model.constraints),
        startup=head,
        scalar_max_for_drain_vector_count=frontier,
        tail_upper=tail,
        audited_owner_count=len(roles),
        audited_positive_paths=paths,
        rhs_before_rounding=required,
        rounded_rhs=rounded,
        hint_slack=slack,
    )
    return model, report, shifted, optional


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("two_rows", type=Path)
    p.add_argument("receipt", type=Path)
    p.add_argument("--startup-budget", type=float, default=8)
    p.add_argument("--probe", type=float)
    args = p.parse_args()
    require(math.isfinite(args.startup_budget) and args.startup_budget > 0, "expected positive startup budget")
    if args.probe is not None:
        require(math.isfinite(args.probe) and args.probe > 0, "expected positive root budget")
    raw, prior = read_model(args.source), args.two_rows.read_bytes()
    model, report, shifted, optional = strengthen(raw, prior, args.startup_budget)
    if args.probe is not None:
        from cpsat_lab import compare_models

        left = cp_model_pb2.CpModelProto.FromString(prior)
        for arm in (left, model):
            linear(
                arm,
                "experiment_shift_plus_optional_at_920",
                [(shifted, 1), *((i, 1) for i in sorted(optional))],
                920,
                920,
            )
        result = compare_models(
            left,
            model,
            stage="root",
            fix={"makespan": 882},
            project="total_shifted_ops",
            deterministic_budget=args.probe,
        )
        report["root"] = result.report
    with args.receipt.open("x") as f:
        json.dump(report, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
