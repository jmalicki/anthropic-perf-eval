"""Replay source scratch lifetimes on the native S907 retiming neighborhood."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import close_bounds, read_model, require
from joint_flow import active, expression, hint_values, in_domain, replay
from optimizer import MAX, MIN
from prefix import task_list
from startup_compare import unique_variable

HERE = Path(__file__).parent
SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
GUIDE_SHA = "76ff830c7fbf69986a16326d908d2f3cb685b22fa2daac8002e4037bfc16e205"
HORIZON = 882
MIDDLE = range(14, HORIZON - 3)


def scratch_intervals(model):
    (row,) = [r for r in model.constraints if r.name == "cumul_scratch"]
    require(row.HasField("cumulative") and not row.enforcement_literal, "expected unconditional scratch capacity")
    cumulative = row.cumulative
    require(not cumulative.capacity.vars and cumulative.capacity.offset == 1535, "scratch capacity changed")
    for index, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
        interval = model.constraints[index]
        require(interval.HasField("interval") and not demand.vars and demand.offset in (1, 8), "unexpected lifetime")
        for item in (interval.interval.start, interval.interval.size, interval.interval.end):
            require(len(item.vars) == 1 and list(item.coeffs) == [1], "unexpected lifetime coordinate")
        yield interval, demand.offset


def scratch_profile(intervals, values, bounds=None):
    """Sweep actual lifetimes, or intervals live in every assignment in a signed hull."""
    delta = Counter()
    malformed = present = 0
    n = len(values)
    for row, demand in intervals:
        if not active(row.enforcement_literal, values):
            continue
        present += 1
        item = row.interval
        if bounds is None:
            begin, end, size = (expression(affine, values) for affine in (item.start, item.end, item.size))
            malformed += size < 0 or begin + size != end
        else:
            begin = -bounds[n + item.start.vars[0]] + item.start.offset
            end = bounds[item.end.vars[0]] + item.end.offset
        if begin < end:
            delta[begin] += demand
            delta[end] -= demand
    load, usage = 0, {}
    for tick in range(min(delta), max(delta)):
        load += delta[tick]
        usage[tick] = load
    peak = max(usage.values())
    return {
        "active_intervals": present,
        "malformed_intervals": malformed,
        "word_ticks": sum(usage.values()),
        "peak": peak,
        "peak_ticks": [tick for tick, words in usage.items() if words == peak],
        "overloaded_ticks": sum(words > 1535 for words in usage.values()),
    }


def fixed_modes(model, values):
    fixed = {i: values[i] for i, variable in enumerate(model.variables) if list(variable.domain) == [0, 1]}
    require(all(v in (0, 1) for v in fixed.values()), "invalid mode value")
    fixed.update({i: v.domain[0] for i, v in enumerate(model.variables) if list(v.domain) == [v.domain[0]] * 2})
    total = unique_variable(model, "total_shifted_ops")
    (row,) = [r for r in model.constraints if r.name == "total_shifted_ops_definition"]
    require(row.HasField("linear") and not row.enforcement_literal, "expected exact shift count")
    linear = row.linear
    require(list(linear.domain) == [0, 0], "expected exact shift count")
    terms = dict(zip(linear.vars, linear.coeffs, strict=True))
    require(terms.pop(total) == -1 and set(terms) <= fixed.keys(), "invalid shift count coordinates")
    fixed[total] = sum(fixed[i] * c for i, c in terms.items())
    return fixed, total


def difference_network(model, values, fixed):
    """Keep valid signed differences after substituting actual modes and constants."""
    n = len(model.variables)
    bounds = [v.domain[0] for v in model.variables] + [-v.domain[-1] for v in model.variables]
    edges = defaultdict(set)
    for i, value in fixed.items():
        bounds[i], bounds[n + i] = value, -value

    def edge(left, right, lag):
        if left == right:
            require(lag <= 0, "inconsistent self edge")
        else:
            edges[left].add((right, lag))
            edges[n + right].add((n + left, lag))

    def substitute(variables, coefficients):
        pairs = list(zip(variables, coefficients, strict=True))
        return [(i, c) for i, c in pairs if i not in fixed], sum(c * fixed[i] for i, c in pairs if i in fixed)

    for row in model.constraints:
        if not active(row.enforcement_literal, values):
            continue
        if row.HasField("linear"):
            linear = row.linear
            entries, offset = substitute(linear.vars, linear.coeffs)
            lo, hi = linear.domain[0], linear.domain[-1]
            if len(entries) == 2 and sorted(c for _, c in entries) == [-1, 1]:
                left = next(i for i, c in entries if c == 1)
                right = next(i for i, c in entries if c == -1)
                if lo != MIN:
                    edge(left, right, lo - offset)
                if hi != MAX:
                    edge(right, left, offset - hi)
            elif len(entries) == 1 and entries[0][1] in (-1, 1):
                ((i, coefficient),) = entries
                if coefficient == -1:
                    lo, hi, offset = -hi, -lo, -offset
                bounds[i] = max(bounds[i], lo - offset)
                bounds[n + i] = max(bounds[n + i], offset - hi)
            elif not entries:
                require(in_domain(offset, linear.domain), f"fixed assignment violates {row.name}")
        elif row.HasField("lin_max"):
            maximum = row.lin_max
            if len(maximum.target.vars) != 1 or list(maximum.target.coeffs) != [1]:
                continue
            (left,) = maximum.target.vars
            for expr in maximum.exprs:
                entries, offset = substitute(expr.vars, expr.coeffs)
                lag = offset + expr.offset - maximum.target.offset
                if not entries:
                    bounds[left] = max(bounds[left], lag)
                elif len(entries) == 1 and entries[0][1] == 1:
                    edge(left, entries[0][0], lag)
    return bounds, edges


def radius_completion(model, guide, fixed, active_clocks, radius):
    bounds, edges = difference_network(model, guide, fixed)
    n = len(model.variables)
    for i in active_clocks:
        date = guide[i]
        movement = radius if date in MIDDLE else 0
        bounds[i] = max(bounds[i], date - movement)
        bounds[n + i] = max(bounds[n + i], -date - movement)
    require(all(bounds[i] <= -bounds[n + i] for i in range(n)), "empty direct clock hull")
    return close_bounds(bounds, edges, {})


def rebuild_lifetimes(model, intervals, point):
    """Evaluate completions, first writes, active read ends, last reads and sizes in order."""
    earliest, latest, equal = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in model.constraints:
        if not row.HasField("linear") or not active(row.enforcement_literal, point):
            continue
        name, linear = row.name, row.linear
        if name.startswith(("completion_ge_", "cse_sub_end_ge_")):
            require(list(linear.coeffs) == [1, -1] and linear.domain[-1] == MAX, "unexpected completion bound")
            out, clock = linear.vars
            earliest[out].append((clock, linear.domain[0]))
        elif name.startswith("scratch_shifted_start_ge_"):
            require(list(linear.coeffs) == [1, -1] and list(linear.domain) == [0, MAX], "unexpected first-write bound")
            clock, out = linear.vars
            latest[out].append(clock)
        elif name.startswith(
            (
                "scratch_shifted_start_eq_cycle_",
                "scratch_end_fma_",
                "scratch_end_vselect_",
                "scratch_delta_end_",
                "scratch_true_end_",
            )
        ):
            require(
                linear.coeffs[0] == 1 and list(linear.domain) == [linear.domain[0]] * 2, "unexpected scratch equality"
            )
            equal[linear.vars[0]].append(
                (linear.domain[0], tuple(zip(linear.vars[1:], linear.coeffs[1:], strict=True)))
            )

    values = point.copy()
    for out, clocks in earliest.items():
        require(all(i not in earliest for i, _ in clocks), "unexpected dependent completion")
        values[out] = max(model.variables[out].domain[0], *(values[i] + offset for i, offset in clocks))
    for out, clocks in latest.items():
        require(all(i not in latest for i in clocks), "unexpected dependent first write")
        values[out] = min(model.variables[out].domain[-1], *(values[i] for i in clocks))
    for out, forms in equal.items():
        require(all(i not in equal for _, terms in forms for i, _ in terms), "unexpected dependent conditional date")
        candidates = {offset - sum(values[i] * c for i, c in terms) for offset, terms in forms}
        require(len(candidates) == 1, "active scratch equalities disagree")
        values[out] = candidates.pop()
    for row in model.constraints:
        if row.HasField("lin_max") and row.name.startswith("scratch_live_end_"):
            definition = row.lin_max
            require(list(definition.target.coeffs) == [1], "unexpected live end")
            (out,) = definition.target.vars
            values[out] = max(expression(read, values) for read in definition.exprs) - definition.target.offset
    for row, _ in intervals:
        if active(row.enforcement_literal, values):
            lifetime = row.interval
            (out,) = lifetime.size.vars
            values[out] = expression(lifetime.end, values) - expression(lifetime.start, values) - lifetime.size.offset
    return values


def study(raw, guidance):
    require(sha256(raw).hexdigest() == SOURCE_SHA and sha256(guidance).hexdigest() == GUIDE_SHA, "input digest differs")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    guide = json.loads(guidance)
    require(len(guide) == len(model.variables) and all(type(x) is int for x in guide), "invalid guidance values")
    intervals = list(scratch_intervals(model))
    incumbent = hint_values(model)
    control = rebuild_lifetimes(model, intervals, incumbent)
    require(
        not replay(model, incumbent)["violations"] and not replay(model, control)["violations"], "invalid 883 control"
    )

    fixed, shift_count = fixed_modes(model, guide)
    fixed[unique_variable(model, "makespan")] = HORIZON
    require(fixed[shift_count] == 907, "guide does not select 907 shifts")
    clocks = {clock for _, clock, guard in task_list(model) if guard is None or active([guard], guide)}
    require(not clocks & fixed.keys() and len(clocks) == 18376, "unexpected issue clock set")
    try:
        radius_completion(model, guide, fixed, clocks, 2)
    except ValueError as error:
        require(str(error).startswith("empty variable hull during closure"), "unexpected radius failure")
        rejection = str(error)
    else:
        raise ValueError("expected a signed difference contradiction at radius two")
    bounds = radius_completion(model, guide, fixed, clocks, 3)
    point = bounds[: len(model.variables)]
    completed = rebuild_lifetimes(model, intervals, point)
    require(all(completed[i] == v for i, v in fixed.items()), "fixed source coordinate changed")
    require(all(completed[i] == point[i] for i in clocks), "active issue clock changed during scratch replay")
    full_replay = replay(model, completed)
    issue_resources = {"cumul_alu", "cumul_valu", "cumul_load", "cumul_flow", "cumul_store", "no_overlap_flow"}
    require(full_replay["violations"].keys() <= issue_resources, "completed point violates other original source rows")
    report = {
        "source_sha256": SOURCE_SHA,
        "guide_sha256": GUIDE_SHA,
        "active_issue_clocks": len(clocks),
        "selected_shifts": completed[shift_count],
        "mandatory_scratch_intervals": sum(not r.enforcement_literal for r, _ in intervals),
        "guarded_scratch_intervals": sum(bool(r.enforcement_literal) for r, _ in intervals),
        "incumbent": scratch_profile(intervals, incumbent),
        "incumbent_rebuilt": scratch_profile(intervals, control),
        "guide_as_archived": scratch_profile(intervals, guide),
        "guide_rebuilt": scratch_profile(intervals, rebuild_lifetimes(model, intervals, guide)),
        "radius_two_rejection": rejection,
        "radius_three_mandatory_part": scratch_profile(intervals, guide, bounds),
        "radius_three_before_rebuild": scratch_profile(intervals, point),
        "radius_three_rebuilt": scratch_profile(intervals, completed),
        "radius_three_source_replay": full_replay,
        "radius_three_assignment_sha256": sha256(json.dumps(completed, separators=(",", ":")).encode()).hexdigest(),
    }
    return report, completed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--guide", type=Path, default=HERE / "scratch-s907-guide.json.gz")
    parser.add_argument("--export", type=Path, help="save the scratch-feasible assignment for diagnostic use")
    args = parser.parse_args()
    report, completed = study(read_model(args.source), read_model(args.guide))
    print(json.dumps(report, indent=2))
    if args.export:
        with args.export.open("x") as out:
            json.dump(completed, out, separators=(",", ":"))


if __name__ == "__main__":
    main()
