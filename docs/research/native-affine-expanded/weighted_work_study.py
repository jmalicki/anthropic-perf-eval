"""Replay weighted work and whole-calendar containment on the expanded native export."""

import gzip
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from ortools.sat import cp_model_pb2

from cpsat_lab import weighted_resource_work

from endpoint import WEIGHT, close_bounds, resource_issues, signed_precedences, tighten

HERE = Path(__file__).resolve().parent
SOURCE = "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0"
CORE_RECEIPT = "2b4c9b9a73d6ba115771751d44e0c0f1c16d76c69915f20b167beba4e9504e1a"


def calendar_issues(model, clock):
    """Absolute releases and makespan-relative tails via original difference paths."""
    n = len(model.variables)
    lo, high = model.variables[clock].domain[0], model.variables[clock].domain[-1]
    _, _, absolute, _, _, absolute_conditional = tighten(model)
    issues = resource_issues(model, absolute, absolute_conditional)
    _, direct, ordinary, guarded = signed_precedences(model)
    paired = {
        target: [(terms, arms[~lit]) for lit, terms in arms.items() if lit >= 0 and ~lit in arms]
        for target, arms in guarded.items()
    }
    # Translate the arithmetic clock x to x + high - M. Source difference
    # rows retain their lags and actual Boolean guards. Its lower bound may
    # stay unchanged; the upper bound grows by at most high - lo.
    shifted = direct[:n] + [v - (high - lo) for v in direct[n:]]
    shifted[clock], shifted[n + clock] = high, -high
    relative = close_bounds(shifted, ordinary, {i: pair for i, pair in paired.items() if pair})
    condition = defaultdict(dict)
    for target, arms in guarded.items():
        for lit, terms in arms.items():
            condition[lit][target] = max(relative[src] + lag for src, lag in terms)
    deadlines = resource_issues(model, relative, condition)
    geometry = {}
    for a, b in zip(issues, deadlines, strict=True):
        if (a.interval, a.resource, a.start, a.guard) != (b.interval, b.resource, b.start, b.guard):
            raise ValueError("inconsistent source issue mapping")
        if a.resource in WEIGHT:
            geometry[a.interval] = (a, high - b.deadline)
    return geometry, (absolute, absolute_conditional, relative, condition, high)


def setup_windows(model, extras, bounds):
    """Use source activation covers to certify releases and tails for shared setups."""
    absolute, absolute_conditional, relative, conditional, high = bounds
    n = len(model.variables)
    incoming, outgoing, covers, implications = (defaultdict(list) for _ in range(4))
    booleans = {i for i, v in enumerate(model.variables) if tuple(v.domain) == (0, 1)}
    extra_clocks = {a.start for a, _ in extras.values()}
    for row in model.constraints:
        guards = frozenset(row.enforcement_literal)
        if not guards and row.HasField("bool_or") and len(row.bool_or.literals) == 2:
            a, b = row.bool_or.literals
            implications[~a].append(b)
            implications[~b].append(a)
        if not row.HasField("linear") or not row.linear.domain:
            continue
        expr = row.linear
        if len(expr.vars) != len(set(expr.vars)):
            continue
        terms = dict(zip(expr.vars, expr.coeffs, strict=True))
        positive = [v for v, c in terms.items() if c == 1]
        negative = [v for v, c in terms.items() if c == -1]
        if (
            not guards
            and len(positive) == 1
            and negative
            and len(terms) == 1 + len(negative)
            and terms.keys() <= booleans
            and expr.domain[-1] <= 0
        ):
            # guard <= sum(children) means at least one child when guard is set.
            covers[positive[0]].append(tuple(negative))
        if len(terms) == 2 and len(positive) == len(negative) == 1 and expr.domain[0] > 0:
            source, target, lag = negative[0], positive[0], expr.domain[0]
            if source in extra_clocks:
                outgoing[source].append((target, lag, guards))
            if target in extra_clocks:
                incoming[target].append((source, lag, guards))

    releases = {}
    tails = {}
    for a, tail in extras.values():
        key = a.start, a.guard
        known = {a.guard, *implications[a.guard]}
        releases[key] = max(
            [
                a.release,
                *(
                    max([absolute[s], *(absolute_conditional[lit].get(s, absolute[s]) for lit in known)]) + lag
                    for s, lag, need in incoming[a.start]
                    if need <= known
                ),
            ]
        )
        tails[key] = tail

    # Each accepted bound is at most the requested cutoff, so this monotone
    # propagation terminates even if an activation-cover graph has a cycle.
    def known_tail(clock, guard):
        ordinary = relative[n + clock]
        direct = conditional[guard].get(n + clock, ordinary)
        return max(high + ordinary, high + direct, tails.get((clock, guard), high + ordinary))

    while True:
        strengthened = False
        for (clock, guard), current in tails.items():
            if current >= 4:
                continue
            for children in covers[guard]:
                if all(
                    any(
                        need <= {guard, child} and known_tail(end, child) + lag >= 4
                        for end, lag, need in outgoing[clock]
                    )
                    for child in children
                ):
                    tails[clock, guard] = 4
                    strengthened = True
                    break
        if not strengthened:
            break
    return {i: (releases[a.start, a.guard], tails[a.start, a.guard]) for i, (a, _) in extras.items()}


def endpoint_composition(raw, model, weights, geometry, bounds):
    costs = Counter()
    for issue, _ in geometry.values():
        if issue.guard is not None:
            costs[issue.guard] += WEIGHT[issue.resource]
    core, extras = {}, {}
    for index, (issue, tail) in geometry.items():
        if issue.guard is None or costs[issue.guard] == costs[~issue.guard]:
            core[index] = (issue, tail)
        else:
            extras[index] = (issue, tail)
    if any(issue.release < 0 or tail < 1 for issue, tail in core.values()):
        raise ValueError("balanced core may issue outside the calendar")
    candidate = setup_windows(model, extras, bounds)
    eligible = {
        i
        for i, (release, tail) in candidate.items()
        if release >= 0 and tail >= 4 and (release >= 3 or WEIGHT[extras[i][0].resource] == 1)
    }
    joint = weighted_resource_work(raw, resources=weights, intervals=core.keys() | eligible)
    used_guards = {lit for charge in joint.charges for lit in (~charge.path[0].before, charge.path[-1].after)}
    charged = {i for i in eligible if extras[i][0].guard in used_guards}
    final = weighted_resource_work(raw, resources=weights, intervals=core.keys() | charged, charges=joint.charges)
    guard_counts = Counter(extras[i][0].guard for i in charged)
    head_credit = sum(WEIGHT[extras[i][0].resource] for i in charged if candidate[i][0] < 3)
    # Existing source-bound head and tail certificates apply to this same
    # balanced core. Additional charged work can use head_credit extra slots
    # in the first three ticks and zero in the last three.
    receipt_bytes = (HERE / "proof.json").read_bytes()
    if sha256(receipt_bytes).hexdigest() != CORE_RECEIPT:
        raise ValueError("unexpected existing core endpoint certificate")
    receipt = json.loads(receipt_bytes)
    if receipt["source_sha256"] != final.source_sha256:
        raise ValueError("core endpoint certificate belongs to a different source")
    endpoint_width = receipt["launch"][-1]["width"]
    head_core = receipt["launch"][-1]["upper"]
    tail_core = receipt["owned_drain"]["three_clock_arithmetic_upper"] + receipt["unowned_credit"]
    if (
        endpoint_width != 3
        or len(core) != receipt["core_interval_alternatives"]
        or final.unconditional_work + final.complementary_work != receipt["core_mass"]
        or final.joint_work != 18
        or head_credit > 3
        or model.variables[model.objective.vars[0]].domain[0] < 6
    ):
        raise ValueError("unexpected weighted workload or endpoint scope")
    rhs = final.minimum_work + 2 * endpoint_width * final.capacity - (head_core + head_credit) - tail_core
    return {
        "balanced_issues": len(core),
        "eligible_optional_issues": len(eligible),
        "charged_optional_issues": {
            i: {
                "guard": extras[i][0].guard,
                "name": model.variables[extras[i][0].start].name,
                "release": candidate[i][0],
                "tail": candidate[i][1],
            }
            for i in sorted(charged)
        },
        "charged_interval_counts_by_guard": dict(guard_counts),
        "charges": [asdict(c) for c in final.charges],
        "charged_work_lower": final.minimum_work,
        "known_core_head_upper": head_core,
        "known_core_tail_upper": tail_core,
        "known_core_receipt_sha256": CORE_RECEIPT,
        "extra_head_upper": head_credit,
        "extra_tail_upper": 0,
        "capacity_rhs": rhs,
        "makespan_floor": -(-rhs // final.capacity),
    }


def measure(raw):
    if sha256(raw).hexdigest() != SOURCE:
        raise ValueError("unexpected expanded source")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    (makespan,) = model.objective.vars
    if (
        list(model.objective.coeffs) != [1]
        or model.objective.offset != 0
        or model.objective.scaling_factor != 1
        or model.variables[makespan].name != "makespan"
    ):
        raise ValueError("source objective is not the positive makespan")
    weights = {i: WEIGHT[row.name] for i, row in enumerate(model.constraints) if row.name in WEIGHT}
    proof = weighted_resource_work(raw, resources=weights)
    geometry, bounds = calendar_issues(model, makespan)
    counted = [i for i, (issue, tail) in geometry.items() if issue.release >= 0 and tail >= 1]
    if len(geometry) != proof.counted_issues:
        raise ValueError("source resource and temporal proofs cover different operation populations")
    timed = weighted_resource_work(raw, resources=weights, intervals=counted, charges=proof.charges)
    excluded = sorted(set(geometry) - set(counted))
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))

    def active(guard):
        return guard is None or hint[max(guard, ~guard)] == int(guard >= 0)

    hint_work = sum(WEIGHT[issue.resource] for issue, _ in geometry.values() if active(issue.guard))
    timed_hint_work = sum(WEIGHT[geometry[i][0].resource] for i in counted if active(geometry[i][0].guard))
    work_summary = asdict(proof)
    del work_summary["residual_costs"]
    return {
        "all_issues": work_summary
        | {
            "joint_work": proof.joint_work,
            "minimum_work": proof.minimum_work,
            "remaining_activation_literals": len(proof.residual_costs),
        },
        "resources": weights,
        "calendar": {
            "counted_issues": timed.counted_issues,
            "excluded_intervals": excluded,
            "unconditional_work": timed.unconditional_work,
            "complementary_work": timed.complementary_work,
            "joint_work": timed.joint_work,
            "minimum_work": timed.minimum_work,
            "remaining_activation_literals": len(timed.residual_costs),
            "floor_from_full_calendar": -(-timed.minimum_work // timed.capacity),
        },
        "endpoint_composition": endpoint_composition(raw, model, weights, geometry, bounds),
        "original_hint": {
            "makespan": hint[makespan],
            "active_issue_work_all": hint_work,
            "active_issue_work_timed_subset": timed_hint_work,
        },
    }


if __name__ == "__main__":
    print(json.dumps(measure(gzip.decompress((HERE / "model.pb.gz").read_bytes())), indent=2, sort_keys=True))
