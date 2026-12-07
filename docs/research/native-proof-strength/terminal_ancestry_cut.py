"""Compile and measure terminal-mode restrictions for the five-choice native stratum."""

import argparse
from hashlib import sha256
from itertools import product
import json
import math
from pathlib import Path

import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from endpoint import read_model, require
from exact_terminal_shifts import build as terminal_model
from joint_flow import hint_values, replay
from optimizer import MIN, MAX, linear, new_var
from scripts.research.cpsat_proto_ops import to_solver_model
from startup_compare import unique_variable
from terminal_lane_ancestry import audit_ancestry

HERE = Path(__file__).parent


def equality_flag(model, name, terms, target, hint):
    flag = new_var(model, name, 0, 1, sum(hint[i] * k for i, k in terms) == target)
    linear(model, name + "_true", terms, target, target, flag)
    linear(model, name + "_false", terms, MIN, MAX, ~flag)
    model.constraints[-1].linear.domain[:] = [MIN, target - 1, target + 1, MAX]
    return flag


def frontier_cases(raw, noptions):
    receipt = json.loads((HERE.parent / "native-w4-service-frontier/frontier-receipt.json").read_text())
    proof = json.loads((HERE / "global-service-certificate.json").read_text())
    digest = sha256(raw).hexdigest()
    require(digest == receipt["source_sha256"] == proof["source_sha256"], "wrong source certificates")
    require((receipt["horizon"], receipt["width"], noptions) == (882, 4, 323), "unexpected geometry")
    head = proof["weighted_prefix"]["upper"]
    drain = proof["drain"]["three_clock_arithmetic_upper"]
    compulsory = proof["drain"]["required_arithmetic_lanes"]
    missing = 60 * (882 - 6) + head + drain - compulsory - 8 * 5
    require((missing, head, drain, compulsory) == (3, 74, 64, 52655), "unexpected endpoint budget")
    vmax = proof["vector_prefix"]["bound"]
    caps = dict.fromkeys(range(vmax + 1), 48)
    for r in receipt["frontier"]:
        if r["status"] == "OPTIMAL":
            for v in caps:
                if v >= r["threshold"]:
                    caps[v] = min(caps[v], r["upper"])
    cases = []
    middle = 882 - 4 - 3
    for v, a in caps.items():
        for credit in range(9):
            # Y = S-X. Solve the two engine budgets for its integer interval.
            low = 6177 + 5 - v - 6 * middle - credit
            high = (12 * middle + a - 3239) // 8
            for y in range(low, high + 1):
                cases.append((v, credit, y))
    require(cases == [(12, 8, 912), (13, 8, 911), (14, 8, 910)], "unexpected frontier cases")
    require(all(6177 + 5 - y == v + 6 * middle + credit for v, credit, y in cases), "vector balance not saturated")
    return cases


def five_choice_shift_patterns():
    """Filter the eight terminal roles, independent of the four actual STORE identities."""
    possible = []
    # Two penultimate jobs, then the (early, early, flexible) groups of each final store.
    for bits in product(range(2), repeat=8):
        early = sum(bits[i] for i in (0, 1, 2, 3, 5, 6))
        flexible = bits[4] + bits[7]
        shifts = early + flexible
        # K5 saturates vector demand. Every unshifted early-only job is on M-3.
        # A shifted flexible group's eight scalar lanes must follow each such sibling.
        forced_late = sum(bits[first + 2] and not all(bits[first : first + 2]) for first in (2, 5))
        if 8 * forced_late > 12:
            continue
        # Early-only lanes may consume at most twelve drain slots; any others occur before it.
        scalar_upper = min(8 * shifts, 24, 12 + 8 * flexible)
        if 8 * (8 - shifts) + scalar_upper >= 61:
            possible.append((early, flexible))
    return possible


def build(raw):
    source, _, baseline, goal, x, options, choices = terminal_model(raw)
    cases = frontier_cases(raw, len(options))
    roles, checks = audit_ancestry(source, goal, choices)
    patterns = five_choice_shift_patterns()
    emax, fmax = map(max, zip(*patterns, strict=True))
    xmax = max(e + f for e, f in patterns)
    require((emax, fmax, xmax) == (1, 1, 2), "unexpected terminal role enumeration")
    shifts = unique_variable(baseline, "total_shifted_ops")
    hint = hint_values(baseline)
    short = equality_flag(baseline, "terminal_query_m882", [(goal, 1)], 882, hint)
    five = equality_flag(baseline, "terminal_query_k5", [(i, 1) for i in options], 5, hint)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(baseline)
    ids = {v.name: i for i, v in enumerate(candidate.variables) if v.name.startswith("terminal_shift_")}
    early, flexible = [], []
    for owner, distance, bit in choices:
        events = flexible if distance == 1 and bit == roles[owner]["flexible"] else early
        events.append((ids[f"terminal_shift_{owner}_{distance}_{bit}"], 1))
    for name, terms, upper in (
        ("early_terminal_shift_limit", early, emax),
        ("flexible_terminal_shift_limit", flexible, fmax),
        ("terminal_shift_limit", [(x, 1)], xmax),
        ("terminal_total_shift_limit", [(shifts, 1)], max(y for _, _, y in cases) + xmax),
    ):
        linear(candidate, name, terms, MIN, upper, short)
        candidate.constraints[-1].enforcement_literal.append(five)
    values = hint_values(candidate)
    require(not replay(candidate, values)["violations"], "full original schedule fails replay")
    return (
        baseline,
        candidate,
        (short, five, shifts),
        {
            "source_sha256": sha256(raw).hexdigest(),
            "baseline_sha256": sha256(baseline.SerializeToString(deterministic=True)).hexdigest(),
            "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
            "owners": len(roles),
            "eligible_role_patterns": len(patterns),
            "conditional_sibling_to_lane_paths": checks,
            "early_channel_terms": len(early),
            "flexible_channel_terms": len(flexible),
            "frontier_cases_v4_c_s_minus_x": cases,
            "replayed_makespan": values[goal],
            "replayed_shifts": values[shifts],
            "replayed_terminal_shifts": values[x],
        },
    )


def decide(model, flags, budget):
    require(model.HasField("objective") and not model.objective.domain, "unexpected restricting objective")
    model.ClearField("objective")
    model.ClearField("solution_hint")
    for i, value in zip(flags, (1, 1, 915), strict=True):
        linear(model, "terminal_mode_decision", [(i, 1)], value, value)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(to_solver_model(model))
    require(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        require(not replay(model, list(solver.response_proto.solution))["violations"], "invalid feasible assignment")
    return {
        "status": solver.status_name(status),
        "requested_deterministic": budget,
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "ortools_version": ortools.__version__,
        "query_sha256": sha256(model.SerializeToString(deterministic=True)).hexdigest(),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--compare", type=float)
    args = p.parse_args()
    if args.compare is not None and (not math.isfinite(args.compare) or args.compare <= 0):
        p.error("--compare requires a positive finite deterministic budget")
    baseline, candidate, flags, summary = build(read_model(args.source))
    print(json.dumps({"certificate": summary}), flush=True)
    if args.compare is not None:
        for label, model in (("baseline", baseline), ("candidate", candidate)):
            print(json.dumps({label: decide(model, flags, args.compare)}), flush=True)
