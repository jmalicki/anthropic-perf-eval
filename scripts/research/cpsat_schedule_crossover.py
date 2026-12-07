"""Search two-parent neighborhoods of a complete exported CP-SAT schedule."""

from __future__ import annotations

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_incumbent_neighborhood import (
    Operations,
    Solutions,
    calendar,
    choose_seams,
    enabled,
    hint_values,
    in_domain,
    value_of,
    write,
)
from scripts.research.solver_budget import budget_stop


def interval_data(model, values):
    active = {}
    for i, row in enumerate(model.constraints):
        if not row.HasField("interval") or not enabled(row.enforcement_literal, values):
            continue
        iv = row.interval
        start, size, end = (value_of(expr, values) for expr in (iv.start, iv.size, iv.end))
        if size < 0 or start + size != end:
            raise ValueError(f"invalid interval assignment at constraint {i}")
        active[i] = start, end
    return active


def makespan_objective(model):
    """Return the makespan variable index for the export dialect used by the study."""
    objective = model.objective
    makespans = [i for i, var in enumerate(model.variables) if var.name == "makespan"]
    if (
        len(makespans) != 1
        or not model.HasField("objective")
        or model.HasField("floating_point_objective")
        or list(objective.vars) != makespans
        or list(objective.coeffs) != [1]
        or objective.scaling_factor != 1
        or objective.offset != 0
    ):
        raise ValueError("expected a single unscaled integer makespan minimization objective")
    domain = objective.domain
    if (
        len(domain) % 2
        or any(lo > hi for lo, hi in zip(domain[::2], domain[1::2], strict=True))
        or any(hi >= lo for hi, lo in zip(domain[1::2], domain[2::2], strict=False))
    ):
        raise ValueError("invalid makespan objective domain")
    return makespans[0]


def verify_assignment(model, values):
    """Verify a complete assignment for the native scheduling constraint dialect."""
    if len(values) != len(model.variables) or any(
        type(val) is not int or not in_domain(v.domain, val) for v, val in zip(model.variables, values, strict=True)
    ):
        raise ValueError("assignment is incomplete or violates a variable domain")
    goal = makespan_objective(model)
    if model.objective.domain and not in_domain(model.objective.domain, values[goal]):
        raise ValueError("assignment violates the original makespan objective domain")
    if not enabled(model.assumptions, values):
        raise ValueError("assignment violates an original assumption")
    intervals = interval_data(model, values)
    for i, row in enumerate(model.constraints):
        if not enabled(row.enforcement_literal, values):
            continue
        kind = row.WhichOneof("constraint")
        if kind == "interval":
            continue
        if kind == "linear":
            expr = row.linear
            val = sum(w * values[j] for j, w in zip(expr.vars, expr.coeffs, strict=True))
            valid = in_domain(expr.domain, val)
        elif kind == "lin_max":
            expr = row.lin_max
            valid = value_of(expr.target, values) == max(value_of(x, values) for x in expr.exprs)
        elif kind == "bool_or":
            valid = any(enabled([lit], values) for lit in row.bool_or.literals)
        elif kind == "exactly_one":
            valid = sum(enabled([lit], values) for lit in row.exactly_one.literals) == 1
        elif kind == "no_overlap":
            active = sorted(intervals[j] for j in row.no_overlap.intervals if j in intervals)
            valid = all(b[0] >= a[1] for a, b in zip(active, active[1:]))
        elif kind == "cumulative":
            pulses = Counter()
            for j, expr in zip(row.cumulative.intervals, row.cumulative.demands, strict=True):
                if j in intervals:
                    start, end = intervals[j]
                    demand = value_of(expr, values)
                    pulses[start] += demand
                    pulses[end] -= demand
            capacity = value_of(row.cumulative.capacity, values)
            occupied = 0
            valid = True
            for t in sorted(pulses):
                occupied += pulses[t]
                if occupied > capacity:
                    valid = False
                    break
        else:
            raise ValueError(f"unsupported verification constraint {kind!r} at {i}")
        if not valid:
            raise ValueError(f"assignment violates {kind} constraint {i} ({row.name})")


def parent_pair(paths):
    candidates = []
    for path in paths:
        raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
        model = cp_model_pb2.CpModelProto.FromString(raw)
        assignment = hint_values(model)
        verify_assignment(model, assignment)
        model.ClearField("solution_hint")
        candidates.append((model, assignment, sha256(raw).hexdigest()))
    model_a, values_a, digest_a = candidates[0]
    model_b, values_b, digest_b = candidates[1]
    if model_a.SerializeToString() != model_b.SerializeToString():
        raise ValueError("the parent models differ outside their hints")
    index = Operations.inspect(model_a)
    goal = index.names["makespan"]
    pair = tuple(sorted(((values_a, digest_a), (values_b, digest_b)), key=lambda x: x[0][goal], reverse=True))
    return model_a, index, pair


def intersect(domain, low, high):
    return [
        end
        for a, b in zip(domain[::2], domain[1::2], strict=True)
        if (left := max(a, low)) <= (right := min(b, high))
        for end in (left, right)
    ]


def is_mode(name):
    return name.startswith(("shift_", "select_choice_", "const_choice_", "const_choice_enc_"))


def common_hint(model, index, best, target):
    for op, i in index.anchors.items():
        if best[i] < target and in_domain(model.variables[i].domain, best[i]):
            model.solution_hint.vars.append(i)
            model.solution_hint.values.append(best[i])
        for j in index.members[op]:
            if is_mode(model.variables[j].name) and in_domain(model.variables[j].domain, best[j]):
                model.solution_hint.vars.append(j)
                model.solution_hint.values.append(best[j])


def relink_hint(model, index, left, right, target):
    """Mix operation decisions across a resource lull without fixing the mix."""
    goal = index.names["makespan"]
    horizon = right[goal]
    rows = calendar(model, right, horizon)
    span = min(32, max(2, horizon // 8))
    cuts = choose_seams(rows, horizon, span)
    cut = next((k for k in cuts if horizon // 4 <= k <= 3 * horizon // 4), horizon // 2)
    counts = Counter()
    for op, i in index.anchors.items():
        # Compare parent timelines at equal fractional progress before
        # choosing one entire operation's placement and encoding.
        early = left[i] * horizon + right[i] * left[goal] < 2 * cut * left[goal]
        parent = right if early else left
        counts["hint_ops_from_shorter" if early else "hint_ops_from_longer"] += 1
        shift = index.names.get(f"shift_{op}")
        select = index.names.get(f"select_choice_{op}")
        for j in index.members[op]:
            name = model.variables[j].name
            active_time = (
                j == i
                or name.startswith("alu_c")
                and shift is not None
                and parent[shift]
                or name.startswith("fma_cycle")
                and select is not None
                and parent[select]
            )
            if active_time:
                value = parent[j] * (target - 1) // (parent[goal] - 1)
            elif is_mode(name):
                value = parent[j]
            else:
                continue
            if in_domain(model.variables[j].domain, value):
                model.solution_hint.vars.append(j)
                model.solution_hint.values.append(value)
    counts["relink_cut"] = cut
    return counts


def restrict(source, index, left, right, target, kind, padding, free_shared_modes=False, lane_envelope=False):
    """Prepare the same makespan target with optional restrictions on primary decisions."""
    goal = index.names["makespan"]
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    goal_var = model.variables[goal]
    goal_var.domain[:] = intersect(goal_var.domain, goal_var.domain[0], target)
    if not goal_var.domain:
        raise ValueError("target is outside the original makespan domain")
    counts = Counter()
    if kind != "unrestricted":
        for i, v in enumerate(model.variables):
            name = v.name
            if i not in index.owner:
                continue
            op = index.owner[i]
            a, b = left[i], right[i]
            shift = index.names.get(f"shift_{op}") if lane_envelope and name.startswith("alu_c") else None
            lane = shift is not None and left[shift] == right[shift] == 1
            time = i == index.anchors[op] or lane
            mode = is_mode(name)
            if mode and free_shared_modes:
                continue
            if time and kind in ("envelope", "relink"):
                # Keep both parental time corridors and room to advance across a
                # lost terminal cycle. Earlier release is still a hypothesis;
                # the original constraints decide whether any mix is feasible.
                low = min(a - (left[goal] - target), b - (right[goal] - target)) - padding
                high = min(target - 1, max(a, b) + padding)
            elif (mode or time) and a == b and (mode or a < target):
                low = high = a
            else:
                continue
            restrict_to = intersect(v.domain, low, high)
            if not restrict_to:
                counts["empty_envelopes_left_open"] += 1
                continue
            if list(v.domain) != restrict_to:
                counts["mode_domains" if mode else "lane_domains" if lane else "cycle_domains"] += 1
                if len(restrict_to) == 2 and restrict_to[0] == restrict_to[1]:
                    counts["fixed_modes" if mode else "fixed_cycles"] += 1
                v.domain[:] = restrict_to
    if kind == "relink":
        counts.update(relink_hint(model, index, left, right, target))
    else:
        common_hint(model, index, right, target)
    return model, counts


def solve(model, index, parent, budget, wall, probe, repair_hint):
    goal = index.names["makespan"]
    cp = cp_model.CpModel()
    if not cp.proto.parse_text_format(str(model)):
        raise ValueError("CP-SAT protobuf import failed")
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.max_deterministic_time = budget
    p.max_time_in_seconds = wall
    p.num_workers = 1
    p.interleave_search = True
    p.random_seed = 1
    p.cp_model_probing_level = probe
    p.repair_hint = repair_hint
    callback = Solutions(cp.get_int_var_from_proto_index(goal), parent, tuple(index.anchors.values()))
    status = solver.status_name(solver.solve(cp, callback))
    r = solver.response_proto
    stop = budget_stop(status, r.deterministic_time, budget, r.wall_time, wall)
    values = list(r.solution) if status in ("OPTIMAL", "FEASIBLE") else None
    return {
        "status": status,
        "stop": stop,
        "best": values[goal] if values else None,
        "bound": r.best_objective_bound if r.best_objective_bound else None,
        "configured_deterministic_time": budget,
        "consumed_deterministic_time": r.deterministic_time,
        "branches": r.num_branches,
        "conflicts": r.num_conflicts,
        "solutions": callback.events,
        "first_nonhint": callback.first_nonhint,
        "origin": r.solution_info,
    }, values


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("parents", nargs=2, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--arm", choices=("unrestricted", "agreement", "envelope", "relink"), action="append")
    p.add_argument("--padding", type=int, default=1)
    p.add_argument("--deterministic-time", type=float, default=1)
    p.add_argument("--wall-backstop", type=float, default=600)
    p.add_argument("--probing", type=int, default=0)
    p.add_argument("--free-shared-modes", action="store_true")
    p.add_argument("--repair-hint", action="store_true")
    p.add_argument("--lane-envelope", action="store_true")
    args = p.parse_args()
    if args.padding < 0 or not all(math.isfinite(x) and x > 0 for x in (args.deterministic_time, args.wall_backstop)):
        p.error("the padding and solve limits must be valid")
    if args.lane_envelope and args.free_shared_modes:
        p.error("the lane envelope requires shared shifted modes to stay fixed")
    if args.lane_envelope and args.repair_hint:
        p.error("OR-Tools 9.15.6755 can abort when repairing a hint with the lane envelope")
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / "report.json"
    if path.exists():
        p.error("use a new output directory")
    try:
        source, index, ((left, hash_left), (right, hash_right)) = parent_pair(args.parents)
    except ValueError as exc:
        p.error(str(exc))
    goal = index.names["makespan"]
    target = right[goal] - 1
    report = {
        "model_without_hints_sha256": sha256(source.SerializeToString()).hexdigest(),
        "parents": [{"score": left[goal], "sha256": hash_left}, {"score": right[goal], "sha256": hash_right}],
        "verified_parents": 2,
        "target": target,
        "agreed_operation_cycles": sum(left[i] == right[i] for i in index.anchors.values()),
        "arms": {},
        "probing": args.probing,
        "padding": args.padding,
        "free_shared_modes": args.free_shared_modes,
        "repair_hint": args.repair_hint,
        "lane_envelope": args.lane_envelope,
    }
    write(path, report)
    for kind in args.arm or ("unrestricted", "agreement", "envelope"):
        model, counts = restrict(
            source, index, left, right, target, kind, args.padding, args.free_shared_modes, args.lane_envelope
        )
        result, values = solve(
            model, index, right, args.deterministic_time, args.wall_backstop, args.probing, args.repair_hint
        )
        if values:
            verify_assignment(source, values)
            if values[goal] > target:
                raise ValueError("solver witness misses the requested target")
            write(args.out / f"{kind}.solution.json", values)
        result |= {
            "native_model_assignment_checked": values is not None,
            "scope": "full" if kind == "unrestricted" else "neighborhood",
            "restrictions": counts,
            "model_sha256": sha256(model.SerializeToString()).hexdigest(),
        }
        report["arms"][kind] = result
        write(path, report)
        print(json.dumps({"arm": kind} | result), flush=True)


if __name__ == "__main__":
    main()
