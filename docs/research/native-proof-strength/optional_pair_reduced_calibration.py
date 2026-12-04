"""Compare source-screened optional pair implications on a reduced compiler export."""

import argparse
from collections import defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from cpsat_lab import compare_proof_effort
from cpsat_lab._model import validate_budget
from cpsat_lab.optional_lags import find_optional_windows
from cpsat_lab.window_screen import screen_optional_windows
from endpoint import read_model, require, signed_precedences
from joint_flow import hint_values, replay

ROOT = Path(__file__).resolve().parent.parent
EXPORTS = {
    "sorted": (
        ROOT / "cpsat-lab-lane-channel/sorted-3r-b16.pb.gz",
        "9abff32046208256baa6e3c4394142bc2e0e5746b2ee6a7ed84c0495b31457a5",
    ),
    "native": (
        ROOT / "cpsat-lab-reduced/native-model.pb.gz",
        "31bcaec9d6c5e9a5aa1aa1503ed7e790d4160528a0addb99c9af8d5781bb1608",
    ),
}
MIN, MAX = -(1 << 63), (1 << 63) - 1


def relative_closure(model, before):
    """Lower-bound each x-before using original domains and complementary guards.

    Each initial bound is min(x)-max(before), with before-before=0. Unguarded
    source differences propagate directly. For complementary guards, take the
    weaker of their separately strongest consequences. Every update is thus
    valid for every assignment, including both values of every mode.
    """
    n = len(model.variables)
    _, _, ordinary, guarded = signed_precedences(model)
    graph = {t: {(s, d) for s, d in edges if s < n} for t, edges in ordinary.items() if t < n}
    pairs = {}
    for target, arms in guarded.items():
        if target >= n:
            continue
        pairs[target] = []
        for literal in arms:
            if literal < 0 or ~literal not in arms:
                continue
            yes = {(s, d) for s, d in arms[literal] if s < n}
            no = {(s, d) for s, d in arms[~literal] if s < n}
            if yes and no:
                pairs[target].append((yes, no))
    successors = defaultdict(set)
    for target, edges in graph.items():
        for source, _ in edges:
            successors[source].add(target)
    for target, alternatives in pairs.items():
        for yes, no in alternatives:
            for source, _ in yes | no:
                successors[source].add(target)
    upper = model.variables[before].domain[-1]
    bounds = [v.domain[0] - upper for v in model.variables]
    bounds[before] = max(bounds[before], 0)
    pending = deque(range(n))
    queued = set(pending)
    while pending:
        target = pending.popleft()
        queued.remove(target)
        value = max([bounds[target], *(bounds[s] + d for s, d in graph.get(target, ()))])
        for yes, no in pairs.get(target, ()):
            value = max(value, min(max(bounds[s] + d for s, d in yes), max(bounds[s] + d for s, d in no)))
        if value > bounds[target]:
            require(target != before or value <= 0, "inconsistent relative source closure")
            bounds[target] = value
            for successor in successors[target] - queued:
                pending.append(successor)
                queued.add(successor)
    return bounds


def path_lag(model, rows, start, end, guard):
    """Independently replay ordered source difference rows under a signed guard."""
    at, total = start, 0
    for idx in rows:
        row = model.constraints[idx]
        require(row.HasField("linear") and list(row.enforcement_literal) in ([], [guard]), "unexpected path guard")
        expr = row.linear
        require(len(expr.vars) == 2 and sorted(expr.coeffs) == [-1, 1], "unexpected path row")
        plus = expr.vars[list(expr.coeffs).index(1)]
        minus = expr.vars[list(expr.coeffs).index(-1)]
        if at == minus and expr.domain[0] != MIN:
            at, lag = plus, expr.domain[0]
        elif at == plus and expr.domain[-1] != MAX:
            at, lag = minus, -expr.domain[-1]
        else:
            raise ValueError("disconnected or unbounded source path")
        total += lag
    require(at == end and total >= 1, "source path lacks unit separation")
    return total


def check_pair(model, resource, pair):
    cumulative = model.constraints[resource].cumulative
    members = dict(zip(cumulative.intervals, cumulative.demands, strict=True))
    require(not cumulative.capacity.vars, "variable capacity")
    seen = set()
    for guard, paths in zip(pair.literals, pair.paths, strict=True):
        for lane in paths:
            require(lane.interval in members and lane.interval not in seen, "interval membership/reuse")
            seen.add(lane.interval)
            row = model.constraints[lane.interval]
            interval = row.interval
            demand = members[lane.interval]
            require(row.HasField("interval") and list(row.enforcement_literal) == [guard], "interval guard mismatch")
            require(
                not demand.vars and demand.offset == 1 and not interval.size.vars and interval.size.offset == 1,
                "non-unit interval",
            )
            require(
                len(interval.start.vars) == 1 and list(interval.start.coeffs) == [1] and interval.start.offset == 0,
                "unsupported issue start",
            )
            clock = interval.start.vars[0]
            path_lag(model, lane.release_rows, pair.before, clock, guard)
            path_lag(model, lane.deadline_rows, clock, pair.after, guard)
    require(len(seen) > cumulative.capacity.offset, "pair fits in one issue tick")
    require(pair.literals[0] != ~pair.literals[1], "mutually exclusive modes")


def make_candidate(kind):
    path, expected = EXPORTS[kind]
    raw = read_model(path)
    require(sha256(raw).hexdigest() == expected, "wrong source digest")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(original)
    require(not replay(original, values)["violations"], "original complete hint fails replay")
    (resource,) = (i for i, c in enumerate(original.constraints) if c.name == "cumul_alu")
    windows = find_optional_windows(raw, cumulative=resource)
    initial = screen_optional_windows(raw, windows=windows, potential=values, minimum_lag=3)
    short = screen_optional_windows(raw, windows=initial.survives, potential=values, minimum_lag=1)
    two = screen_optional_windows(raw, windows=initial.survives, potential=values, minimum_lag=2)
    certified = set(short.path_and_domain + short.path_only + short.domain_only)
    complemented = {}
    for window in short.survives:
        if window.before not in complemented:
            complemented[window.before] = relative_closure(original, window.before)
        require(complemented[window.before][window.after] >= 1, "no source-proof baseline for affine row")
        certified.add(window)
    require(certified == set(initial.survives), "missing source-proof baseline for affine pair")
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    pairs = []
    counts = {"affine": 0, "guarded": 0}
    for window in initial.survives:
        for pair in window.pairs():
            check_pair(original, resource, pair)
            row = candidate.constraints.add()
            row.linear.vars.extend([pair.after, pair.before])
            row.linear.coeffs.extend([1, -1])
            offset = 1
            for literal in pair.literals:
                if literal >= 0:
                    row.linear.vars.append(literal)
                    row.linear.coeffs.append(-1)
                else:
                    row.linear.vars.append(~literal)
                    row.linear.coeffs.append(1)
                    offset += 1
            row.linear.domain.extend([offset, MAX])
            row.name = "source_pair_affine"
            counts["affine"] += 1
            pairs.append((pair.before, pair.after, *pair.literals))
    require(not replay(candidate, values)["violations"], "source hint fails candidate replay")
    require(
        original.variables == candidate.variables
        and list(candidate.constraints[: len(original.constraints)]) == list(original.constraints),
        "source changed",
    )
    require(
        candidate.objective == original.objective and candidate.solution_hint == original.solution_hint,
        "objective or hint changed",
    )
    return (
        raw,
        candidate,
        {
            "source_sha256": expected,
            "windows": len(windows),
            "surviving_windows": len(initial.survives),
            "baseline_one_path": len(short.path_and_domain) + len(short.path_only),
            "baseline_one_domain_only": len(short.domain_only),
            "baseline_one_unproved": len(short.survives),
            "baseline_two_plain_path_or_domain": len(two.path_and_domain) + len(two.path_only) + len(two.domain_only),
            "baseline_one_complementary_guard": len(short.survives),
            "complementary_guard_lags": [complemented[w.before][w.after] for w in short.survives],
            "source_arcs": initial.source_arcs,
            "source_negative_arcs": initial.source_negative_arcs,
            "candidate_rows": counts,
            "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
            "row_keys_sha256": sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest(),
            "hint_verified": True,
            "source_variables": len(original.variables),
            "source_constraints": len(original.constraints),
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=EXPORTS, default="sorted")
    parser.add_argument("--budget", type=float, default=8)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    validate_budget(args.budget)
    with args.output.open("x") as f:
        raw, candidate, audit = make_candidate(args.case)
        result = {
            "case": args.case,
            "audit": audit,
            "comparison": compare_proof_effort(raw, candidate, deterministic_budget=args.budget, random_seed=args.seed),
        }
        json.dump(result, f, indent=2)
        f.write("\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
