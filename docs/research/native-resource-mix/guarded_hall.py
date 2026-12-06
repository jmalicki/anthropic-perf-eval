"""Trace an endpoint-conditional VALU Hall certificate back to source literals."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from project import enabled
from endpoint import objective_cap, read_model, require, signed_precedences
from optimizer import MAX, MIN, linear, new_var
from prefix import CAPACITY, task_list


def hall_window(horizon):
    """Return the nonempty half-open VALU window and its capacity."""
    require(type(horizon) is int and horizon >= 6, "Hall horizon must be an integer of at least 6")
    start, end = 3, horizon - 2
    capacity = CAPACITY["cumul_valu"] * (end - start)
    require(capacity <= MAX, "Hall window capacity exceeds the supported integer range")
    return start, end, capacity


def selected_arcs(proto, hint, exclude_modes):
    _, bounds, ordinary, guarded = signed_precedences(proto)
    outgoing = defaultdict(list)
    for dst, terms in sorted(ordinary.items()):
        for src, lag in sorted(terms):
            outgoing[src].append((dst, lag, ()))
    for dst, arms in sorted(guarded.items()):
        for lit, terms in sorted(arms.items()):
            index = lit if lit >= 0 else ~lit
            if enabled(hint, lit) and not proto.variables[index].name.startswith(exclude_modes):
                for src, lag in sorted(terms):
                    outgoing[src].append((dst, lag, (("mode", lit, 0),)))
    return bounds, outgoing


def traced_closure(bounds, outgoing, seeds):
    """Propagate difference bounds, retaining the assumptions for each chosen path."""
    n = len(bounds) // 2
    supports = [frozenset()] * len(bounds)
    for kind, clock, tick in seeds:
        index, value = (clock, tick) if kind == "release" else (n + clock, -tick)
        if bounds[index] < value:
            bounds[index] = value
            supports[index] = frozenset({(kind, clock, tick)})
    require(all(bounds[i] <= -bounds[n + i] for i in range(n)), "contradictory seed bounds")
    pending = deque(sorted(outgoing))
    queued = set(pending)
    while pending:
        src = pending.popleft()
        queued.remove(src)
        for dst, lag, guard in outgoing[src]:
            bound = bounds[src] + lag
            if bound <= bounds[dst]:
                continue
            opposite = dst + n if dst < n else dst - n
            require(bound <= -bounds[opposite], f"empty hull during closure at index {dst % n}")
            bounds[dst] = bound
            supports[dst] = supports[src].union(guard)
            if dst in outgoing and dst not in queued:
                pending.append(dst)
                queued.add(dst)
    return supports


def hall_terms(proto, tasks, stages, start, end):
    """Count each active unit-VALU issue whose two proof paths meet the window."""
    require(0 <= start < end, "Hall window must be nonempty and half-open")
    n = len(proto.variables)
    groups = Counter()
    for engine, clock, literal in tasks:
        if engine != "cumul_valu":
            continue
        proof_left = next((supports[clock] for bounds, supports in stages if start <= bounds[clock]), None)
        proof_right = next((supports[n + clock] for bounds, supports in stages if bounds[n + clock] > -end), None)
        if proof_left is None or proof_right is None:
            continue
        proof = proof_left | proof_right
        if literal is not None:
            proof |= {("mode", literal, 0)}
        groups[tuple(sorted(proof))] += 1
    return groups


def derive(raw, horizon, use_prefix, use_suffix, exclude_modes, *, pin_prefix=True, pin_suffix=True):
    start, end, capacity = hall_window(horizon)
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    clock = objective_cap(proto, horizon)
    lower = proto.constraints.add().linear
    lower.vars.append(clock)
    lower.coeffs.append(1)
    lower.domain.extend([horizon, horizon])
    hint = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    require(clock in hint and 0 < horizon <= hint[clock], "expected an original makespan hint")
    tasks = [task for task in task_list(proto) if enabled(hint, task[2])]
    require(len({clock for _, clock, _ in tasks}) == len(tasks), "active issues must have distinct clocks")
    prefix, suffix = start, 4
    bounds, graph = selected_arcs(proto, hint, exclude_modes)
    seeds = []
    prefix_clocks = []
    suffix_stores = []
    for engine, issue, _ in tasks:
        tick = hint[issue]
        if tick < prefix and use_prefix and pin_prefix:
            seeds.extend((("release", issue, tick), ("deadline", issue, tick)))
        if engine == "cumul_valu":
            if tick < prefix:
                prefix_clocks.append(proto.variables[issue].name)
            elif use_prefix:
                seeds.append(("release", issue, prefix))
        if engine == "cumul_store":
            if tick >= hint[clock] - suffix:
                suffix_stores.append(proto.variables[issue].name)
                if use_suffix and pin_suffix:
                    translated = tick - (hint[clock] - horizon)
                    seeds.extend((("release", issue, translated), ("deadline", issue, translated)))
            elif use_suffix:
                seeds.append(("deadline", issue, horizon - suffix - 1))
    ordinary = {src: [edge for edge in edges if not edge[2]] for src, edges in graph.items()}
    stages = []
    for selected, initial in ((ordinary, []), (ordinary, seeds), (graph, seeds)):
        current = bounds.copy()
        stages.append((current, traced_closure(current, selected, initial)))
    groups = hall_terms(proto, tasks, stages, start, end)
    return (
        proto,
        groups,
        {
            "source_sha256": sha256(raw).hexdigest(),
            "horizon": horizon,
            "window": [start, end],
            "prefix_membership": use_prefix,
            "suffix_store_membership": use_suffix,
            "pin_prefix": pin_prefix and use_prefix,
            "pin_suffix_stores": pin_suffix and use_suffix,
            "drop_guard_families": list(exclude_modes),
            "prefix_valu_clocks": sorted(prefix_clocks),
            "suffix_store_clocks": sorted(suffix_stores),
            "compulsory_valu": sum(groups.values()),
            "capacity": capacity,
        },
    )


def score_groups(groups):
    """Group issue-presence sums by their shared clock facts."""
    scores = defaultdict(Counter)
    for proof, count in groups.items():
        modes = [literal for kind, literal, _ in proof if kind == "mode"]
        require(len(modes) <= 1, "use only ordinary precedence paths when materializing the cut")
        times = tuple(fact for fact in proof if fact[0] != "mode")
        scores[times][modes[0] if modes else None] += count
    return scores


def presence_sum(counts):
    offset = counts[None]
    terms = Counter()
    for lit, count in counts.items():
        if lit is None:
            continue
        if lit < 0:
            offset += count
            terms[~lit] -= count
        else:
            terms[lit] += count
    return offset, [(index, coefficient) for index, coefficient in terms.items() if coefficient]


def add_hall_cut(model, groups, horizon, capacity):
    """Encode an already-proved conditional Hall inequality."""
    require(type(horizon) is int and 0 < horizon < MAX, "invalid Hall activation horizon")
    require(type(capacity) is int and 0 <= capacity <= MAX, "invalid Hall capacity")
    require(all(type(count) is int and count > 0 for count in groups.values()), "invalid Hall issue count")
    require(sum(groups.values()) <= MAX, "Hall issue count exceeds the supported integer range")
    scores = score_groups(groups)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    makespan = model.objective.vars[0]
    nvars, nrows = len(model.variables), len(model.constraints)
    active = new_var(model, "exact_hall_horizon", 0, 1, int(hint[makespan] == horizon))
    linear(model, "at_hall_horizon", [(makespan, 1)], horizon, horizon, active)
    other = model.constraints.add(name="outside_hall_horizon", enforcement_literal=[~active]).linear
    other.vars.append(makespan)
    other.coeffs.append(1)
    other.domain.extend([MIN, horizon - 1, horizon + 1, MAX])
    predicates = {}
    total = []
    constant = 0
    for facts, counts in sorted(scores.items()):
        offset, terms = presence_sum(counts)
        if not facts:
            constant = offset
            total.extend(terms)
            continue
        for fact in facts:
            if fact in predicates:
                continue
            kind, clock, tick = fact
            low, high = (tick, MAX) if kind == "release" else (MIN, tick)
            off_low, off_high = (MIN, tick - 1) if kind == "release" else (tick + 1, MAX)
            bit = new_var(model, f"hall_{kind}_{clock}_{tick}", 0, 1, int(low <= hint[clock] <= high))
            predicates[fact] = bit
            hint[bit] = int(low <= hint[clock] <= high)
            linear(model, "hall_clock_fact", [(clock, 1)], low, high, bit)
            linear(model, "hall_clock_complement", [(clock, 1)], off_low, off_high, ~bit)
        guards = [predicates[fact] for fact in facts]
        contribution = offset + sum(hint[index] * k for index, k in terms) if all(hint[g] for g in guards) else 0
        score = new_var(model, f"hall_score_{len(total)}", 0, sum(counts.values()), contribution)
        row = model.constraints.add(name="active_hall_score", enforcement_literal=guards).linear
        row.vars.extend([score, *(i for i, _ in terms)])
        row.coeffs.extend([1, *(-k for _, k in terms)])
        row.domain.extend([offset, offset])
        for guard in guards:
            linear(model, "inactive_hall_score", [(score, 1)], 0, 0, ~guard)
        total.append((score, 1))
    linear(model, "lifted_valu_hall", total, MIN, capacity - constant, active)
    return {
        "boundary_combinations": len(scores),
        "clock_predicates": len(predicates),
        "added_variables": len(model.variables) - nvars,
        "added_constraints": len(model.constraints) - nrows,
    }


def emit(raw, groups, report):
    horizon = report["horizon"]
    start, end, capacity = hall_window(horizon)
    require(report["window"] == [start, end], "Hall proof window differs from the derived window")
    require(type(report["capacity"]) is int and report["capacity"] == capacity, "Hall proof capacity differs")
    require(report["source_sha256"] == sha256(raw).hexdigest(), "Hall proof source differs")
    require(report["compulsory_valu"] == sum(groups.values()), "Hall proof count differs")
    options = [
        report[key] for key in ("prefix_membership", "suffix_store_membership", "pin_prefix", "pin_suffix_stores")
    ]
    require(all(type(option) is bool for option in options), "invalid Hall proof boundary options")
    require(report["drop_guard_families"] == [""], "Hall emission requires ordinary paths")
    use_prefix, use_suffix, pin_prefix, pin_suffix = options
    _, checked, _ = derive(raw, horizon, use_prefix, use_suffix, ("",), pin_prefix=pin_prefix, pin_suffix=pin_suffix)
    require(groups == checked, "Hall proof groups differ from the source derivation")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    return model, add_hall_cut(model, checked, horizon, capacity)


def compare(raw, candidate, horizon, budget):
    from cpsat_lab import compare_proof_effort
    from study import certificate_for_snapshot

    certificate = certificate_for_snapshot(raw, horizon - 1, 3)
    require(certificate["deficit"] > 0, "independent endpoint certificate did not exclude the preceding horizon")
    baseline = cp_model_pb2.CpModelProto.FromString(raw)
    clock = baseline.objective.vars[0]
    for model in (baseline, candidate):
        linear(model, "verified_endpoint_lower_bound", [(clock, 1)], horizon, MAX)
    return {
        "certified_lower": horizon,
        "lower_bound_certificate_deficit": certificate["deficit"],
        "lower_bound_prefix_deterministic_time": sum(row["deterministic_time"] for row in certificate["prefix"]),
        "paired": compare_proof_effort(baseline, candidate, deterministic_budget=budget),
    }


def footprint(groups):
    facts = set().union(*(set(proof) for proof in groups))
    count_by_group_size = Counter()
    for proof, count in groups.items():
        count_by_group_size[len(proof)] += count
    return {
        "distinct_conjunctions": len(groups),
        "distinct_support_atoms": dict(Counter(kind for kind, _, _ in facts)),
        "claused_issue_counts_by_support_size": dict(count_by_group_size),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, default=882, help="exact makespan of at least 6 (default: 882)")
    parser.add_argument("--drop-prefix", action="store_true")
    parser.add_argument("--drop-suffix", action="store_true")
    parser.add_argument("--drop-guard-family", action="append", default=[])
    parser.add_argument("--ordinary-only", action="store_true")
    parser.add_argument("--unpin-prefix", action="store_true")
    parser.add_argument("--unpin-suffix", action="store_true")
    parser.add_argument("--write-model", type=Path)
    parser.add_argument("--compare-budget", type=float)
    args = parser.parse_args()
    try:
        hall_window(args.horizon)
    except ValueError as error:
        parser.error(str(error))
    raw = read_model(args.source)
    exclude_modes = ("",) if args.ordinary_only else tuple(args.drop_guard_family)
    if (args.write_model or args.compare_budget is not None) and exclude_modes != ("",):
        parser.error("model output and comparison require --ordinary-only")
    _, groups, report = derive(
        raw,
        args.horizon,
        not args.drop_prefix,
        not args.drop_suffix,
        exclude_modes,
        pin_prefix=not args.unpin_prefix,
        pin_suffix=not args.unpin_suffix,
    )
    report.update(footprint(groups))
    if args.write_model or args.compare_budget is not None:
        model, size = emit(raw, groups, report)
        data = model.SerializeToString(deterministic=True)
        if args.write_model:
            with args.write_model.open("xb") as stream:
                stream.write(data)
        report.update(size, cut_model_sha256=sha256(data).hexdigest())
        if args.compare_budget is not None:
            report.update(compare(raw, model, args.horizon, args.compare_budget))
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
