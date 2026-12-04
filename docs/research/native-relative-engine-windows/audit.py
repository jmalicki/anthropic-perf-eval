"""Audit absolute-release and objective-relative-tail capacity in the native export."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
from ortools.sat import cp_model_pb2 as pb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "native-proof-strength"))
from choice_lags import consumer_disjunctions  # noqa: E402
from drain import complement_rules  # noqa: E402
from endpoint import boolean_index, close_bounds, read_model, signed_precedences  # noqa: E402
from prefix import CAPACITY, task_list  # noqa: E402


@dataclass(frozen=True)
class Issue:
    release: int
    tail: int
    guard: int | None
    clock: int


def conditional_bounds(values, positive, successors):
    """Reuse a closed base when one true literal activates extra differences."""
    result = values.copy()
    pending = deque()
    additional = defaultdict(list)
    changes = Counter()

    def tighten(target, value):
        if result[target] < value:
            result[target] = value
            changes[target] += 1
            if changes[target] > len(result):
                raise ValueError("conditional difference closure failed to converge")
            pending.append(target)

    for target, source, lag in positive:
        additional[source].append((target, lag))
        tighten(target, result[source] + lag)
    while pending:
        origin = pending.popleft()
        for group in (successors.get(origin, ()), additional.get(origin, ())):
            for target, lag in group:
                tighten(target, result[origin] + lag)
    return result


def mode_lags(proto, ordinary, guarded):
    """Project x - y >= L + b and canonicalize b through proved equalities."""
    names = [v.name for v in proto.variables]
    n = len(names)
    aliases = {}
    for row in proto.constraints:
        if not row.HasField("linear") or row.enforcement_literal or list(row.linear.domain) != [0, 0]:
            continue
        vars_ = list(row.linear.vars)
        if len(vars_) != 2 or sorted(row.linear.coeffs) != [-1, 1]:
            continue
        extra = next((i for i in vars_ if names[i].startswith("select_fma_extra_")), None)
        choice = next((i for i in vars_ if names[i].startswith("select_choice_")), None)
        if extra is not None and choice is not None and list(proto.variables[choice].domain) == [0, 1]:
            if extra in aliases and aliases[extra] != choice:
                raise ValueError("ambiguous select-mode alias")
            aliases[extra] = choice
    recognized = 0
    for row in proto.constraints:
        if not row.HasField("linear") or row.enforcement_literal or not row.name.startswith("select_prec_"):
            continue
        terms = dict(zip(row.linear.vars, row.linear.coeffs, strict=True))
        if len(row.linear.vars) != 3 or sorted(terms.values()) != [-1, -1, 1] or row.linear.domain[0] <= -(1 << 50):
            continue
        extra = next((i for i, k in terms.items() if i in aliases and k == -1), None)
        if extra is None:
            continue
        src = next(i for i, k in terms.items() if k == -1 and i != extra)
        dst = next(i for i, k in terms.items() if k == 1)
        lag = row.linear.domain[0]
        for target, source in ((dst, src), (n + src, n + dst)):
            ordinary[target].add((source, lag))
            guarded[target][aliases[extra]].add((source, lag + 1))
        recognized += 1
    return {"mode_aliases": len(aliases), "ternary_lags": recognized}


def read_temporal(proto, include_modes):
    n = len(proto.variables)
    (objective,) = proto.objective.vars
    if (
        list(proto.objective.coeffs) != [1]
        or proto.objective.scaling_factor != 1
        or proto.objective.offset != 0
        or proto.variables[objective].name != "makespan"
    ):
        raise ValueError("expected the unscaled native makespan objective")
    _, direct, ordinary, guarded = signed_precedences(proto)
    mode_stats = mode_lags(proto, ordinary, guarded) if include_modes else {}
    pairs = complement_rules(guarded)
    release = close_bounds(direct.copy(), ordinary, pairs)
    relative = [float("-inf")] * (2 * n)
    relative[n + objective] = 0
    tail = close_bounds(relative, ordinary, pairs)
    successors = defaultdict(set)
    for target, terms in ordinary.items():
        for origin, lag in terms:
            successors[origin].add((target, lag))
    by_guard = defaultdict(list)
    for target, arms in guarded.items():
        for guard, predecessors in arms.items():
            for origin, lag in predecessors:
                by_guard[guard].append((target, origin, lag))

    booleans = {i for i, v in enumerate(proto.variables) if list(v.domain) == [0, 1]}
    disjunctions = consumer_disjunctions(proto, booleans)
    return release, tail, successors, by_guard, guarded, disjunctions, mode_stats


def issue_windows(tasks, n, release, tail, guarded, alternatives, condition=None):
    """Use only rows justified by the event's own presence and the probe."""
    out = {engine: [] for engine in CAPACITY}

    def point(bounds, i, literal):
        terms = guarded.get(i, {}).get(literal, ())
        return max(bounds[i], max((bounds[src] + lag for src, lag in terms), default=bounds[i]))

    for resource, clock, guard in tasks:
        if condition is not None and guard == ~condition:
            continue
        lo = max(0, point(release, clock, guard))
        lag = point(tail, n + clock, guard)
        lag = max(
            [lag] + [min(point(tail, n + clock, branch) for branch in arms) for arms in alternatives.get(guard, ())]
        )
        if lag >= 1:
            out[resource].append(Issue(lo, int(lag), None if guard == condition else guard, clock))
    return out


def contained_matrix(issues, horizon):
    """For each (R,D), count events with release >= R and tail >= D."""
    histogram = np.zeros((horizon + 1, horizon + 1), dtype=np.int32)
    for event in issues:
        histogram[min(event.release, horizon), min(event.tail, horizon)] += 1
    return histogram[::-1, ::-1].cumsum(axis=0).cumsum(axis=1)[::-1, ::-1]


def coefficients(issues, release, tail):
    counts = Counter(event.guard for event in issues if event.release >= release and event.tail >= tail)
    offset = counts.pop(None, 0)
    terms = Counter()
    for guard, count in sorted(counts.items()):
        if guard >= 0:
            terms[guard] += count
        else:
            offset += count
            terms[~guard] -= count
    return offset, {i: k for i, k in terms.items() if k}


def append_capacity(proto, engine, release, tail, offset, terms, condition=None):
    """Emit the exact cardinality bound with a defined zero-capacity branch."""
    (makespan,) = proto.objective.vars
    threshold = release + tail - 1
    floor = proto.variables[makespan].domain[0]
    capacity = CAPACITY[engine]

    def row(label, pairs, low, high, guards):
        cons = proto.constraints.add(name=label, enforcement_literal=guards).linear
        for index, coef in pairs:
            cons.vars.append(index)
            cons.coeffs.append(coef)
        cons.domain.extend((low, high))

    name = f"relative_{engine}_{release}_{tail}" + (f"_when_{condition}" if condition is not None else "")
    minimum, maximum = -(1 << 63), (1 << 63) - 1
    presence = [] if condition is None else [condition]
    if floor < threshold:
        idx = len(proto.variables)
        proto.variables.add(name=name + "_window_exists", domain=[0, 1])
        hint = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
        if makespan in hint:
            proto.solution_hint.vars.append(idx)
            proto.solution_hint.values.append(int(hint[makespan] >= threshold))
        row(name + "_has_window", [(makespan, 1)], threshold, maximum, [idx])
        row(name + "_empty_window", [(makespan, 1)], minimum, threshold - 1, [~idx])
        row(name + "_empty_count", sorted(terms.items()), minimum, -offset, presence + [~idx])
        presence += [idx]
    row(
        name,
        [(makespan, -capacity), *sorted(terms.items())],
        minimum,
        -offset - capacity * threshold,
        presence,
    )


def tight_window(issues, horizon, capacity):
    count = contained_matrix(issues, horizon)
    coordinate = np.arange(horizon + 1)
    size = horizon + 1 - coordinate[:, None] - coordinate[None, :]
    slack = capacity * np.maximum(size, 0) - count
    allowed = (size > 0) & (count > 0)
    finite = np.where(allowed, slack, np.iinfo(np.int32).max)
    r, d = np.unravel_index(finite.argmin(), finite.shape)
    return {
        "chosen": len(issues),
        "window": [int(r), int(d)],
        "contained": int(count[r, d]),
        "slots": int(max(size[r, d], 0) * capacity),
        "slack": int(finite[r, d]),
        "overfull_windows": int(np.count_nonzero((slack < 0) & (count > 0))),
    }


def active(issue, choices):
    guard = issue.guard
    return guard is None or choices[guard if guard >= 0 else ~guard] == int(guard >= 0)


def study(raw, horizon, probe, emitted=None, include_modes=True):
    proto = pb.CpModelProto.FromString(raw)
    n = len(proto.variables)
    names = [v.name for v in proto.variables]
    choices = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    tasks = task_list(proto)
    for _, clock, guard in tasks:
        if proto.variables[clock].domain[0] < 0:
            raise ValueError("the issue domain permits a negative release")
        if guard is not None:
            boolean_index(proto, guard)
    release, tail, successors, by_guard, guarded, alternatives, mode_stats = read_temporal(proto, include_modes)
    windows = issue_windows(tasks, n, release, tail, guarded, alternatives)
    result = {
        "source_sha256": sha256(raw).hexdigest(),
        "target_horizon": horizon,
        "mode_dependent_precedence": mode_stats,
        "resources": {},
    }
    for engine, issues in windows.items():
        selected = [issue for issue in issues if active(issue, choices)]
        result["resources"][engine] = {
            "certified_intervals": len(issues),
            "all_possible_interval_pressure": tight_window(issues, horizon, CAPACITY[engine]),
            "original_selectors": tight_window(selected, horizon, CAPACITY[engine]),
        }
    if probe:
        conditional_probe(
            result, proto, tasks, choices, windows, release, tail, successors, by_guard, guarded, alternatives, horizon
        )
    summarized = []
    flow_tail = result["resources"]["cumul_flow"]["all_possible_interval_pressure"]["window"][1]
    for engine, r, d in (
        ("cumul_flow", 0, flow_tail),
        ("cumul_load", 0, 22),
        ("cumul_alu", 1, 2),
        ("cumul_alu", 2, 2),
        ("cumul_valu", 1, 2),
    ):
        offset, terms = coefficients(windows[engine], r, d)
        summarized.append(
            {
                "engine": engine,
                "release": r,
                "tail": d,
                "offset": offset,
                "terms": len(terms),
                "chosen_count": offset + sum(choices[i] * k for i, k in terms.items()),
                "limit_at_target": CAPACITY[engine] * max(0, horizon - r - d + 1),
            }
        )
        append_capacity(proto, engine, r, d, offset, terms)
    result["unrestricted_rows"] = summarized
    if emitted is not None:
        with emitted.open("xb") as stream:
            stream.write(proto.SerializeToString(deterministic=True))
    return result


def conditional_probe(
    result, proto, tasks, choices, windows, release, tail, successors, by_guard, guarded, alternatives, horizon
):
    # FLOW is the near-saturated resource. Probe each side of its FMA-vs-FLOW switches.
    n = len(proto.variables)
    flow = "cumul_flow"
    flow_tasks = [task for task in tasks if task[0] == flow]
    select = [i for i, v in enumerate(proto.variables) if v.name.startswith("select_choice_")]
    additions = []
    infeasible = []
    gain_without_overload = 0
    coordinate = np.arange(horizon + 1)
    slots = np.maximum(horizon + 1 - coordinate[:, None] - coordinate[None, :], 0)
    guards = {item.guard for item in windows[flow] if item.guard is not None}
    if any(~guard in guards for guard in guards):
        raise ValueError("FLOW contains both polarities, so potential pressure would overcount")
    for i in select:
        for lit in (i, ~i):
            lo = conditional_bounds(release, by_guard[lit], successors)
            hi = conditional_bounds(tail, by_guard[lit], successors)
            subset = issue_windows(flow_tasks, n, lo, hi, guarded, alternatives, condition=lit)[flow]
            before = contained_matrix([issue for issue in windows[flow] if issue.guard != ~lit], horizon)
            after = contained_matrix(subset, horizon)
            gain = after - before
            excess = after - slots
            useful = (gain > 0) & (excess > 0)
            gain_without_overload = max(gain_without_overload, int(gain.max()))
            if np.any(useful):
                choice = np.where(useful, gain, 0)
                r, d = (int(x) for x in np.unravel_index(choice.argmax(), choice.shape))
                offset, terms = coefficients(subset, r, d)
                additions.append(
                    (int(gain[r, d]), int(excess[r, d]), proto.variables[i].name, int(lit >= 0), r, d, offset, terms)
                )
            mandatory = contained_matrix([issue for issue in subset if issue.guard is None], horizon) - slots
            if np.any(mandatory > 0):
                r, d = (int(x) for x in np.unravel_index(mandatory.argmax(), mandatory.shape))
                infeasible.append((proto.variables[i].name, int(lit >= 0), r, d, int(mandatory[r, d])))
    result["probe"] = {
        "select_literals_probed": 2 * len(select),
        "nontrivial_improvements": len(additions),
        "largest_count_increase_any_window": gain_without_overload,
        "individually_excluded_modes": infeasible,
        "strongest": [
            {
                "gained_max_count": gain,
                "maximum_excess": excess,
                "condition": [name, value],
                "window": [r, d],
                "offset": offset,
                "terms": {proto.variables[i].name: k for i, k in terms.items()},
            }
            for gain, excess, name, value, r, d, offset, terms in sorted(additions, reverse=True)[:4]
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--horizon", type=int, default=882)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--write-model", type=Path)
    parser.add_argument("--without-mode-lags", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            study(read_model(args.model), args.horizon, args.probe, args.write_model, not args.without_mode_lags),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
