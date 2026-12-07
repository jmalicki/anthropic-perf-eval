"""Test full-kernel compulsory engine-window demand at the minimum arithmetic mix."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import heapq
import json
from pathlib import Path
import sys

import numpy as np
from ortools.sat import cp_model_pb2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "native-proof-strength"))
from drain import complement_rules  # noqa: E402
from endpoint import boolean_index, close_bounds, objective_cap, read_model, signed_precedences, tighten  # noqa: E402
from prefix import CAPACITY, task_list  # noqa: E402


WEIGHT = {"cumul_alu": 1, "cumul_valu": 8}


def enabled(assignment, literal):
    if literal is None:
        return True
    return bool(assignment[literal]) if literal >= 0 else not assignment[~literal]


def window_stats(issues, horizon, capacity):
    """Count tasks wholly enclosed in every inclusive window using 2-D sums."""
    if any(lo > hi for lo, hi, _ in issues):
        return {"empty_windows": sum(lo > hi for lo, hi, _ in issues)}
    exact = np.zeros((horizon, horizon), dtype=np.int32)
    if issues:
        np.add.at(exact, ([lo for lo, _, _ in issues], [hi for _, hi, _ in issues]), 1)
    contained = exact[::-1].cumsum(axis=0)[::-1].cumsum(axis=1)
    ticks = np.arange(horizon)
    slack = capacity * (ticks[None, :] - ticks[:, None] + 1) - contained
    slack[ticks[:, None] > ticks[None, :]] = np.iinfo(np.int32).max
    a, b = np.unravel_index(slack.argmin(), slack.shape)
    return {
        "tightest_window": [int(a), int(b + 1)],
        "contained": int(contained[a, b]),
        "capacity_slack": int(slack[a, b]),
        "overloaded_windows": int(np.count_nonzero(slack < 0)),
    }


def edf(issues, horizon, capacity):
    remaining = sorted((lo, hi, index) for lo, hi, index in issues)
    cursor = 0
    ready = []
    scheduled = []
    for tick in range(horizon):
        while cursor < len(remaining) and remaining[cursor][0] <= tick:
            _, deadline, index = remaining[cursor]
            heapq.heappush(ready, (deadline, index))
            cursor += 1
        for _ in range(min(capacity, len(ready))):
            deadline, index = heapq.heappop(ready)
            if deadline < tick:
                return None
            scheduled.append((index, tick))
    if len(scheduled) != len(issues):
        return None
    return scheduled


def aggregate_rows(proto, tasks):
    """Prove an affine engine-count inequality for every horizon in the original model."""
    raw_names = [v.name for v in proto.variables]
    horizon = raw_names.index("makespan")
    n = len(raw_names)
    _, _, ordinary, guarded = signed_precedences(proto)
    # A value d is a derived lower bound of the form -makespan + d.
    anchor = [float("-inf")] * (2 * n)
    anchor[n + horizon] = 0
    relative = close_bounds(anchor, ordinary, complement_rules(guarded))
    disjunctions = {}
    boolean_vars = {i for i, v in enumerate(proto.variables) if all(x in (0, 1) for x in v.domain)}
    for row in proto.constraints:
        if (
            row.HasField("linear")
            and len(row.enforcement_literal) == 1
            and row.linear.vars
            and all(i in boolean_vars for i in row.linear.vars)
            and all(coefficient == 1 for coefficient in row.linear.coeffs)
            and row.linear.domain[0] >= 1
        ):
            disjunctions.setdefault(row.enforcement_literal[0], []).append(tuple(row.linear.vars))

    offsets = Counter()
    counts = {resource: Counter() for resource in CAPACITY}
    from_disjunction = Counter()
    for resource, start, guard in tasks:
        if proto.variables[start].domain[0] < 0:
            raise ValueError("could not prove issue start nonnegative")

        def lag(literal):
            return max(
                (relative[src] + d for src, d in guarded.get(n + start, {}).get(literal, ())),
                default=relative[n + start],
            )

        if max(relative[n + start], lag(guard)) < 1:
            if not any(
                all(max(relative[n + start], lag(arm)) >= 1 for arm in arms) for arms in disjunctions.get(guard, ())
            ):
                raise ValueError(f"could not bound {resource} issue {raw_names[start]} by makespan - 1")
            from_disjunction[resource] += 1

        if guard is None:
            offsets[resource] += 1
        elif guard >= 0:
            counts[resource][boolean_index(proto, guard)] += 1
        else:
            counts[resource][boolean_index(proto, guard)] -= 1
            offsets[resource] += 1

    summary = {}
    for resource, count in counts.items():
        row = proto.constraints.add(name=f"exact_issue_count_{resource}").linear
        row.vars.append(horizon)
        row.coeffs.append(CAPACITY[resource])
        grouped = Counter()
        for i, coeff in sorted(count.items()):
            if coeff:
                row.vars.append(i)
                row.coeffs.append(-coeff)
                tags = ("shift_", "cse_sub_active_", "select_choice_", "const_choice_enc_", "const_choice_")
                family = next((tag for tag in tags if raw_names[i].startswith(tag)), raw_names[i])
                grouped[family, coeff] += 1
        row.domain.extend((offsets[resource], 2**63 - 1))
        summary[resource] = {
            "offset": offsets[resource],
            "capacity": CAPACITY[resource],
            "count_terms": [
                {"family": family, "coefficient": k, "count": total} for (family, k), total in sorted(grouped.items())
            ],
            "deadlines_requiring_guard_disjunction": from_disjunction[resource],
        }
    return summary


def study(source, horizon, selected_bounds, strengthen):
    proto = cp_model_pb2.CpModelProto.FromString(source)
    tasks = task_list(proto)
    exact = aggregate_rows(proto, tasks)
    if strengthen is not None:
        with strengthen.open("xb") as stream:
            stream.write(proto.SerializeToString())
    objective_cap(proto, horizon)
    _, _, bounds, ordinary, guarded, conditional = tighten(proto)
    n = len(proto.variables)
    given = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    if selected_bounds:
        for target, arms in guarded.items():
            for literal, terms in arms.items():
                if enabled(given, literal):
                    ordinary[target].update(terms)
        bounds = close_bounds(bounds, ordinary, {})
        if any(bounds[i] > -bounds[n + i] for i in range(n)):
            raise ValueError("the hinted choices contradict a difference bound at this horizon")
    by_engine = {resource: [] for resource in CAPACITY}
    arithmetic = Counter()
    for issue, (resource, start, guard) in enumerate(tasks):
        if resource in WEIGHT:
            arithmetic[guard] += WEIGHT[resource]
        if enabled(given, guard):
            arm = conditional.get(guard, {})
            lo = max(0, bounds[start], arm.get(start, bounds[start]))
            hi = min(horizon - 1, -max(bounds[n + start], arm.get(n + start, bounds[n + start])))
            by_engine[resource].append((lo, hi, issue))
    guards = {i if i >= 0 else ~i for i in arithmetic if i is not None}
    arithmetic_floor = arithmetic[None] + sum(min(arithmetic[i], arithmetic[~i]) for i in guards)
    chosen_work = sum(value for literal, value in arithmetic.items() if enabled(given, literal))
    unbalanced = Counter(abs(arithmetic[i] - arithmetic[~i]) for i in guards if arithmetic[i] != arithmetic[~i])
    engine_records = {}
    result = {
        "source_sha256": sha256(source).hexdigest(),
        "makespan_upper": horizon,
        "hint_makespan": next(given[i] for i, var in enumerate(proto.variables) if var.name == "makespan"),
        "arithmetic_floor": arithmetic_floor,
        "exact_engine_rows": exact,
        "unbalanced_arithmetic_guards_by_penalty": dict(sorted(unbalanced.items())),
        "hint_choice_arithmetic": chosen_work,
        "close_selected_precedences": selected_bounds,
        "engines": engine_records,
    }
    for resource, issues in by_engine.items():
        capacity = CAPACITY[resource]
        assignment = edf(issues, horizon, capacity)
        stats = window_stats(issues, horizon, capacity)
        if bool(stats.get("overloaded_windows") or stats.get("empty_windows")) == (assignment is not None):
            raise ValueError("EDF and the exhaustive window count disagree")
        record = {
            "issues": len(issues),
            "available": capacity * horizon,
            "window_projection_feasible": assignment is not None,
            **stats,
        }
        if assignment is not None:
            clocks = dict(assignment)
            if not all(lo <= clocks[index] <= hi for lo, hi, index in issues):
                raise ValueError("EDF witness missed a time window")
            if max(Counter(clocks.values()).values(), default=0) > capacity:
                raise ValueError("EDF witness exceeds capacity")
            record["witness_sha256"] = sha256(
                json.dumps(sorted(assignment), separators=(",", ":")).encode()
            ).hexdigest()
        engine_records[resource] = record
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--horizon", type=int, default=882)
    parser.add_argument("--selected-bounds", action="store_true")
    parser.add_argument("--write-strengthened", type=Path)
    args = parser.parse_args()
    if args.horizon <= 0:
        parser.error("horizon must be positive")
    print(
        json.dumps(study(read_model(args.model), args.horizon, args.selected_bounds, args.write_strengthened), indent=2)
    )


if __name__ == "__main__":
    main()
