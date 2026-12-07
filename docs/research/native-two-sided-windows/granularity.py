"""Check the mixed-engine interval relaxation at the native 887-cycle boundary."""

import argparse
import base64
from collections import Counter, defaultdict
from hashlib import sha256
from heapq import heappop, heappush
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from endpoint import WEIGHT, close_bounds, objective_cap, require, signed_precedences, tighten
from prefix import CAPACITY, task_list

SOURCE = "dd1bc42eec73d567ebc97eb1f2e2894837d37ab58fb8fa59cc66a51b7068ed4a"
HORIZON = 887
FIRST_FULL, LAST_FULL = 3, 883
WITNESS = Path(__file__).with_name("h887-interval-witness.json")
INT_MIN, INT_MAX = -(1 << 63), (1 << 63) - 1


def activity(literal, modes):
    return modes[max(literal, ~literal)] == int(literal >= 0)


def mode_census(source, tasks, boolean_ids):
    charge = Counter()
    compulsory = Counter()
    issue_counts = Counter()
    for engine, _, guard in tasks:
        if engine not in WEIGHT:
            continue
        if guard is None:
            compulsory[engine] += 1
        else:
            charge[guard] += WEIGHT[engine]
            issue_counts[engine, guard] += 1
    balanced = {g for g in charge if g >= 0 and charge[g] == charge[~g]}
    require(len(balanced) == 3925 and all(charge[g] == 8 for g in balanced), "unexpected balanced choices")
    require(
        all(issue_counts["cumul_alu", mode] == 8 and issue_counts["cumul_valu", ~mode] == 1 for mode in balanced),
        "balanced choices must replace one VALU with eight ALUs",
    )
    require(compulsory == {"cumul_alu": 3167, "cumul_valu": 2304}, "unexpected compulsory arithmetic")
    core = sum(compulsory[e] * w for e, w in WEIGHT.items()) + 8 * len(balanced)
    require(core == 52999, "unexpected core arithmetic demand")

    capped = cp_model_pb2.CpModelProto()
    capped.CopyFrom(source)
    objective_cap(capped, HORIZON)
    add_choice_lags(capped, set(boolean_ids))
    _, _, bounds, _, _, conditional = tighten(capped)
    issues = issues_with_consumer_deadlines(capped, set(boolean_ids), bounds, conditional)
    # Endpoint service makes the interior ticks fully occupied by balanced and
    # compulsory arithmetic. Conditioned windows for noncore issues cannot
    # rely on exchanging that service for a different physical encoding.
    extra = [
        i for i in issues if i.resource in WEIGHT and i.guard is not None and max(i.guard, ~i.guard) not in balanced
    ]
    forced = {i.guard for i in extra if FIRST_FULL <= i.release <= i.deadline <= LAST_FULL}
    require(
        len(forced) == 459 and all(i.resource == "cumul_valu" and i.guard >= 0 for i in extra if i.guard in forced),
        "unexpected interior-only VALU modes",
    )
    counts = Counter(source.variables[g].name.rsplit("_", 1)[0] for g in forced)
    require(counts == {"select_choice": 324, "cse_sub_active": 135}, "unexpected forced modes")
    escape = [i for i in extra if i.guard not in forced]
    require(
        len(escape) == 16
        and all(i.resource == "cumul_alu" and i.release >= 1 and i.deadline <= LAST_FULL for i in escape),
        "unexpected placement window for the remaining optional arithmetic",
    )
    return balanced, forced, counts


def fixed_mode_bounds(source, modes):
    """Reclose timing after substituting encoding choices in original source rows."""
    reduced = cp_model_pb2.CpModelProto()
    reduced.variables.extend(source.variables)
    reduced.objective.CopyFrom(source.objective)
    objective_cap(reduced, HORIZON)
    for row in source.constraints:
        if not all(activity(g, modes) for g in row.enforcement_literal):
            continue
        if row.HasField("bool_or"):
            require(any(activity(g, modes) for g in row.bool_or.literals), f"Boolean row failed: {row.name}")
        elif row.HasField("lin_max"):
            reduced.constraints.add().lin_max.CopyFrom(row.lin_max)
        elif row.HasField("linear"):
            expr = row.linear
            terms = list(zip(expr.vars, expr.coeffs, strict=True))
            offset = sum(c * modes[i] for i, c in terms if i in modes)
            clocks = [(i, c) for i, c in terms if i not in modes]
            if not clocks:
                allowed = zip(expr.domain[::2], expr.domain[1::2], strict=True)
                require(any(a <= offset <= b for a, b in allowed), f"Boolean linear row failed: {row.name}")
                continue
            out = reduced.constraints.add().linear
            out.vars.extend(i for i, _ in clocks)
            out.coeffs.extend(c for _, c in clocks)
            out.domain.extend(x if x in (INT_MIN, INT_MAX) else x - offset for x in expr.domain)
    _, direct, edges, _ = signed_precedences(reduced)
    closed = close_bounds(direct, edges, {})
    n = len(source.variables)
    return closed[:n], [-x for x in closed[n:]]


def match(windows, capacity):
    """Allocate independent unit issues by earliest deadline."""
    releases = defaultdict(list)
    for key, (release, deadline) in windows.items():
        require(0 <= release <= deadline < len(capacity), f"invalid issue window for task {key}")
        releases[release].append((deadline, key))
    ready = []
    placement = {}
    for tick, slots in enumerate(capacity):
        for job in releases[tick]:
            heappush(ready, job)
        for _ in range(min(slots, len(ready))):
            _, key = heappop(ready)
            placement[key] = tick
    return placement


def verify_placement(windows, capacity, placement, *, exact=False):
    require(placement.keys() == windows.keys(), "incomplete issue placement")
    require(all(windows[k][0] <= t <= windows[k][1] for k, t in placement.items()), "issue outside its window")
    used = Counter(placement.values())
    require(all(used[t] <= slots for t, slots in enumerate(capacity)), "engine over capacity")
    if exact:
        require(all(used[t] == slots for t, slots in enumerate(capacity)), "arithmetic service profile not met")


def check(raw, witness):
    require(sha256(raw).hexdigest() == witness["source_sha256"] == SOURCE, "unexpected source model")
    require(witness["target"] == HORIZON, "unexpected horizon")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    tasks = task_list(source)
    boolean_ids = [i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]]
    data = base64.b64decode(witness["selected_modes_base64"], validate=True)
    require(len(boolean_ids) == witness["boolean_count"] and len(data) == (len(boolean_ids) + 7) // 8, "mode size")
    selected = {i: (data[j // 8] >> (j % 8)) & 1 for j, i in enumerate(boolean_ids)}
    balanced, forced, counts = mode_census(source, tasks, boolean_ids)
    require(all(not activity(g, selected) for g in forced), "witness uses an interior-only unbalanced mode")
    shifts = sum(selected[g] for g in balanced)
    require(shifts == witness["shifted_operations"] == 928, "unexpected shift count")

    release, deadline = fixed_mode_bounds(source, selected)
    result = {}
    ends = {"startup": [0] * 3, "drain": [0] * 3}
    for e, slots in CAPACITY.items():
        windows = {
            k: (release[clock], deadline[clock])
            for k, (engine, clock, guard) in enumerate(tasks)
            if e == engine and (guard is None or activity(guard, selected))
        }
        cap = [slots] * HORIZON
        if e in WEIGHT:
            suffix = e.removeprefix("cumul_")
            start, drain = witness["startup"][suffix], witness["drain"][suffix]
            require(
                len(start) == len(drain) == 3
                and all(0 <= x <= slots for x in start + drain)
                and witness["saturated_middle"][suffix] == slots,
                "unexpected endpoint capacity",
            )
            cap[:3], cap[-3:] = start, drain
            for key, profile in (("startup", start), ("drain", drain)):
                ends[key] = [a + WEIGHT[e] * b for a, b in zip(ends[key], profile, strict=True)]
        placed = match(windows, cap)
        verify_placement(windows, cap, placed, exact=e in WEIGHT)
        result[e.removeprefix("cumul_")] = len(placed)
    require(sum(ends["startup"]) == 75 and ends["drain"] == [48, 16, 0], "unexpected endpoint service")
    return {"horizon": HORIZON, "shifts": shifts, "forced_modes": dict(counts), "issues": result, **ends}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--witness", type=Path, default=WITNESS)
    args = parser.parse_args()
    print(json.dumps(check(args.model.read_bytes(), json.loads(args.witness.read_bytes())), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
