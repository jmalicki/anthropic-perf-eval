"""Repair a shortened incumbent with the complete native CP-SAT model."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.solver_budget import budget_stop

_OPERATION = re.compile(
    r"(?:c(\d+)|alu_c(\d+)_\d+|fma_cycle_(\d+)|shift_(\d+)|select_choice_(\d+)|const_choice_(\d+)|const_choice_enc_(\d+)_\d+)"
)


@dataclass
class Operations:
    anchors: dict
    members: dict
    owner: dict
    names: dict
    precedences: tuple

    @classmethod
    def inspect(cls, model):
        anchors, members, owner, names = {}, defaultdict(list), {}, {}
        for i, var in enumerate(model.variables):
            names[var.name] = i
            if match := _OPERATION.fullmatch(var.name):
                op = int(next(g for g in match.groups() if g is not None))
                if match.group(1) is not None:
                    anchors[op] = i
                members[op].append(i)
                owner[i] = op
        if not anchors or set(members) - anchors.keys():
            raise ValueError("expected a complete native model with named operation cycles")
        precedences = []
        for c in model.constraints:
            if c.name.startswith("prec_") and c.HasField("linear"):
                linear = c.linear
                if all(i in owner for i in linear.vars):
                    precedences.append((c, tuple(owner[i] for i in linear.vars)))
        return cls(anchors, dict(members), owner, names, tuple(precedences))


def hint_values(model):
    values = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    return [
        values[i] if i in values else v.domain[0] if len(v.domain) == 2 and v.domain[0] == v.domain[1] else None
        for i, v in enumerate(model.variables)
    ]


def in_domain(domain, value):
    return bisect_right(domain, value) % 2 == 1 or value in domain


def value_of(expression, assignment):
    return expression.offset + sum(c * assignment[i] for i, c in zip(expression.vars, expression.coeffs, strict=True))


def enabled(literals, assignment):
    return all(assignment[i] if i >= 0 else not assignment[-i - 1] for i in literals)


def calendar(model, assignment, horizon):
    """Extract unit issue demand from active cumulative intervals."""
    rows = []
    for c in model.constraints:
        if not c.HasField("cumulative") or not enabled(c.enforcement_literal, assignment):
            continue
        row = c.cumulative
        capacity = value_of(row.capacity, assignment)
        if not 0 < capacity <= 32:
            continue
        used = [0] * horizon
        for j, demand in zip(row.intervals, row.demands, strict=True):
            interval = model.constraints[j]
            if (
                not enabled(interval.enforcement_literal, assignment)
                or value_of(interval.interval.size, assignment) != 1
            ):
                continue
            cycle = value_of(interval.interval.start, assignment)
            if 0 <= cycle < horizon:
                used[cycle] += value_of(demand, assignment)
        if any(used):
            rows.append((capacity, used))
    return rows


def choose_seams(rows, horizon, span):
    """Rank cuts by the weakest normalized resource slack in each repair window."""
    if not rows:
        raise ValueError("no named-format cumulative issue resources were active")
    candidates = []
    for seam in range(horizon):
        lo, hi = max(0, seam - span // 2), min(horizon, seam + (span + 1) // 2)
        slack = [100 * ((hi - lo) * cap - sum(row[lo:hi])) // cap for cap, row in rows]
        candidates.append((min(slack), sum(slack), seam))
    selected = []
    for _, _, seam in sorted(candidates, reverse=True):
        if all(abs(seam - previously) >= max(1, span // 2) for previously in selected):
            selected.append(seam)
    return selected


def operation_values(model, index, hint, seam, drop):
    """Translate an operation's active timestamps; preserve its encoding choices."""
    moved = {}
    times = {}
    for op, members in index.members.items():
        points = []
        for i in members:
            name = model.variables[i].name
            active = (
                i == index.anchors[op]
                or name.startswith("alu_c")
                and hint[index.names[f"shift_{op}"]]
                or name.startswith("fma_cycle")
                and hint[index.names[f"select_choice_{op}"]]
            )
            if active:
                t = hint[i]
                points.append(t)
                moved[i] = t - drop if t >= seam else t
            elif not name.startswith(("alu_c", "fma_cycle")):
                moved[i] = hint[i]
        times[op] = min(points), max(points)
    return moved, times


def constant(expression, fixed):
    """Return the value of an affine expression with singleton operands."""
    if any(fixed[i] is None for i in expression.vars):
        return None
    return value_of(expression, fixed)


def fixed_presence(literals, fixed):
    pending = False
    for lit in literals:
        value = fixed[lit if lit >= 0 else -lit - 1]
        if value is None:
            pending = True
        elif bool(value) != (lit >= 0):
            return False
    return None if pending else True


def fold_calendar(model):
    """Substitute exact occupancy of fixed intervals into cumulative resources.

    The unchanged interval rows still validate their start/size/end relations.
    Variable indices and enforcement on the resource row are preserved.
    """
    fixed = [v.domain[0] if len(v.domain) == 2 and v.domain[0] == v.domain[1] else None for v in model.variables]
    segments = {}
    removed = inserted = 0
    for i in range(len(model.constraints)):
        constraint = model.constraints[i]
        if not constraint.HasField("cumulative"):
            continue
        row = constraint.cumulative
        pulses = Counter()
        dynamic = []
        inactive = 0
        fixed_intervals = 0
        for j, demand in zip(row.intervals, row.demands, strict=True):
            source = model.constraints[j]
            active = fixed_presence(source.enforcement_literal, fixed)
            if active is False:
                inactive += 1
                continue
            lo = constant(source.interval.start, fixed)
            size = constant(source.interval.size, fixed)
            weight = constant(demand, fixed)
            if active and lo is not None and size is not None and weight is not None and size >= 0 and weight >= 0:
                pulses[lo] += weight
                pulses[lo + size] -= weight
                fixed_intervals += 1
            else:
                dynamic.append((j, demand.__class__.FromString(demand.SerializeToString())))
        blocks = []
        start, occupancy = 0, 0
        for stop, change in sorted(pulses.items()):
            if not change:
                continue
            if occupancy:
                blocks.append((start, stop, occupancy))
            start, occupancy = stop, occupancy + change
        if occupancy:
            raise ValueError("fixed occupancy does not sum to zero")
        if inactive + fixed_intervals <= len(blocks):
            continue
        del row.intervals[:]
        del row.demands[:]
        for j, demand in dynamic:
            row.intervals.append(j)
            row.demands.add().CopyFrom(demand)
        for lo, hi, weight in blocks:
            key = lo, hi
            if key not in segments:
                segments[key] = len(model.constraints)
                replacement = model.constraints.add()
                replacement.name = "incumbent_calendar"
                replacement.interval.start.offset = lo
                replacement.interval.size.offset = hi - lo
                replacement.interval.end.offset = hi
            row.intervals.append(segments[key])
            row.demands.add(offset=weight)
        removed += inactive + fixed_intervals
        inserted += len(blocks)
    return {"resource_intervals_removed": removed, "fixed_calendar_segments": inserted}


def restrict(model, index, hint, target, seam, span):
    """Return a full-model copy with only temporary neighborhood restrictions."""
    goal = index.names["makespan"]
    drop = hint[goal] - target
    moved, times = operation_values(model, index, hint, seam, drop)
    lo, hi = seam - span // 2, seam + (span + 1) // 2
    free = {op for op, (first, last) in times.items() if first < hi and last >= lo}
    for i, value in moved.items():
        if not in_domain(model.variables[i].domain, value):
            free.add(index.owner[i])
    limit_hits = 0
    for c, ops in index.precedences:
        if any(op in free for op in ops) or not enabled(c.enforcement_literal, hint):
            continue
        terms = zip(c.linear.vars, c.linear.coeffs, strict=True)
        lhs = sum(coeff * moved.get(i, hint[i]) for i, coeff in terms)
        if not in_domain(c.linear.domain, lhs):
            free.update(ops)
            limit_hits += 1

    result = cp_model_pb2.CpModelProto()
    result.CopyFrom(model)
    fixed = 0
    for i, value in moved.items():
        if index.owner[i] not in free:
            result.variables[i].domain[:] = [value, value]
            fixed += 1
    result.variables[goal].domain[:] = [
        x
        for a, b in zip(model.variables[goal].domain[::2], model.variables[goal].domain[1::2], strict=True)
        if a <= target
        for x in (a, min(b, target))
    ]
    if not result.variables[goal].domain:
        raise ValueError(f"target {target} is outside the makespan domain")
    # Keep only trustworthy fixed hints. CP-SAT rederives interval and liveness auxiliaries.
    result.ClearField("solution_hint")
    for i, value in moved.items():
        if index.owner[i] not in free:
            result.solution_hint.vars.append(i)
            result.solution_hint.values.append(value)
    return result, {
        "seam": seam,
        "span": span,
        "free_operations": len(free),
        "fixed_variables": fixed,
        "cross_window_precedence_repairs": limit_hits,
    }


class Solutions(cp_model.CpSolverSolutionCallback):
    def __init__(self, makespan, incumbent, anchors):
        super().__init__()
        self.makespan = makespan
        self.incumbent = incumbent
        self.anchors = anchors
        self.events = []
        self.first_nonhint = None

    def on_solution_callback(self):
        score = self.value(self.makespan)
        event = {"makespan": score, "deterministic_time": self.deterministic_time, "branches": self.num_branches}
        if not self.events or self.events[-1]["makespan"] > score:
            self.events.append(event)
        if self.first_nonhint is None:
            values = self.response_proto.solution
            if len(values) == len(self.incumbent) and any(a != b for a, b in zip(values, self.incumbent, strict=True)):
                self.first_nonhint = event | {
                    "changed_operation_cycles": sum(values[i] != self.incumbent[i] for i in self.anchors)
                }


def solve(proto, goal, budget, wall, seed, incumbent, anchors):
    model = cp_model.CpModel()
    if not model.proto.parse_text_format(str(proto)):
        raise ValueError("CP-SAT protobuf import failed")
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.max_deterministic_time = budget
    p.max_time_in_seconds = wall
    p.num_workers = 1
    p.random_seed = seed
    p.interleave_search = True
    callback = Solutions(model.get_int_var_from_proto_index(goal), incumbent, anchors)
    status = solver.status_name(solver.solve(model, callback))
    r = solver.response_proto
    consumed = r.deterministic_time
    stop = budget_stop(status, consumed, p.max_deterministic_time, r.wall_time, p.max_time_in_seconds)
    stop = {"dtime": "deterministic budget", "early stop": "other", "invalid model": "other"}.get(stop, stop)
    values = list(r.solution) if r.solution else None
    return (
        {
            "status": status,
            "stop": stop,
            "budget": budget,
            "deterministic_time": consumed,
            "branches": r.num_branches,
            "conflicts": r.num_conflicts,
            "best": values[goal] if values else None,
            "bound": r.best_objective_bound,
            "solutions": callback.events,
            "first_nonhint": callback.first_nonhint,
        },
        values,
    )


def write(path, payload):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    tmp.replace(path)


def with_hint(proto, values):
    result = cp_model_pb2.CpModelProto()
    result.CopyFrom(proto)
    result.ClearField("solution_hint")
    result.solution_hint.vars.extend(range(len(values)))
    result.solution_hint.values.extend(values)
    return result


def makespan_floor(proto, goal):
    floor = proto.variables[goal].domain[0]
    for c in proto.constraints:
        if not c.enforcement_literal and c.HasField("linear") and list(c.linear.vars) == [goal]:
            coefficient = c.linear.coeffs[0]
            if coefficient > 0:
                floor = max(floor, -(-c.linear.domain[0] // coefficient))
    return floor


def repair_windows(proto, current, horizon, args):
    spans = tuple(dict.fromkeys(min(horizon, w) for w in (args.span, args.span * 2, args.span * 4)))
    if args.strategy == "warm-tail":
        for span in spans:
            yield horizon - (span + 1) // 2, span
        return

    rows = calendar(proto, current, horizon)
    ranks = [(span, args.seam or choose_seams(rows, horizon, span)) for span in spans]
    # Interleave widths so a promising seam can get more freedom before we
    # exhaust the narrow cuts.
    for rank in range(max(len(order) for _, order in ranks)):
        for span, order in ranks:
            if rank < len(order) and 0 <= order[rank] < horizon:
                yield order[rank], span


def improve(proto, index, incumbent, args, record):
    goal = index.names["makespan"]
    lower = makespan_floor(proto, goal)
    current = incumbent
    used = 0.0

    def attempt(model, budget, details):
        nonlocal current, used
        response, values = solve(
            model, goal, budget, args.wall_backstop, args.seed, current, tuple(index.anchors.values())
        )
        before = used
        used += response["deterministic_time"]
        if values is not None and values[goal] < current[goal]:
            current = values
        record(
            details
            | response
            | {
                "before_deterministic_time": before,
                "cumulative_deterministic_time": used,
                "incumbent": current[goal],
            },
            current if current[goal] < incumbent[goal] else None,
        )
        return response

    reserve = args.deterministic_time * args.full_fraction
    if args.strategy in ("compress", "warm-tail"):
        while used < args.deterministic_time - reserve and current[goal] > lower:
            horizon = current[goal]
            if args.target is not None and horizon <= args.target:
                return
            for seam, span in repair_windows(proto, current, horizon, args):
                left = args.deterministic_time - reserve - used
                if left <= 0:
                    break
                warm_tail = args.strategy == "warm-tail"
                target = horizon if warm_tail else horizon - 1
                local, details = restrict(proto, index, current, target, seam, span)
                if warm_tail:
                    # With zero translation, every fixed operation keeps its
                    # original time. The complete incumbent remains feasible.
                    local = with_hint(local, current)
                if args.fold_calendar:
                    details |= fold_calendar(local)
                response = attempt(
                    local,
                    min(left, args.slice_time),
                    details | {"scope": "neighborhood", "target": target},
                )
                if response["stop"] == "wall-clock backstop" or response["status"] == "MODEL_INVALID":
                    return
                if current[goal] < horizon:
                    break
            if current[goal] == horizon:
                break
        if current[goal] == lower or args.target is not None and current[goal] <= args.target:
            return
    left = args.deterministic_time - used
    if left > 0:
        model = proto if current is incumbent else with_hint(proto, current)
        attempt(model, left, {"scope": "full"})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("model", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--strategy", choices=("hinted", "compress", "warm-tail"), default="compress")
    p.add_argument("--deterministic-time", type=float, required=True)
    p.add_argument("--slice-time", type=float, default=0.1)
    p.add_argument("--span", type=int, default=32)
    p.add_argument("--fold-calendar", action=argparse.BooleanOptionalAction, default=False)
    p.add_argument("--full-fraction", type=float, default=0.25)
    p.add_argument("--target", type=int, help="stop compression after attaining this score")
    p.add_argument("--wall-backstop", type=float, default=900)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--seam", type=int, action="append", help="override the ranking for a diagnostic arm")
    a = p.parse_args()
    budgets = (a.deterministic_time, a.slice_time, a.wall_backstop)
    if not all(math.isfinite(x) and x > 0 for x in budgets) or a.span <= 0:
        p.error("budgets and span must be positive")
    if not 0 <= a.full_fraction <= 1:
        p.error("--full-fraction must be between zero and one")
    raw = a.model.read_bytes()
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    ind = Operations.inspect(proto)
    goal = ind.names["makespan"]
    incumbent = hint_values(proto)
    if any(v is None for v in incumbent):
        raise ValueError("expected a complete incumbent assignment in the model hint")
    if any(not in_domain(var.domain, value) for var, value in zip(proto.variables, incumbent, strict=True)):
        raise ValueError("the incumbent hint violates a variable domain")
    horizon = incumbent[goal]
    if a.target is not None and not makespan_floor(proto, goal) <= a.target < horizon:
        p.error("--target must be between the exported floor and the incumbent")
    if a.seam and a.strategy == "warm-tail":
        p.error("warm-tail selects windows ending at the incumbent horizon")
    if a.seam and any(not 0 <= seam < horizon for seam in a.seam):
        p.error("seams must be valid incumbent cycle indices")
    a.out.mkdir(parents=True, exist_ok=True)
    if (a.out / "report.json").exists():
        p.error("use a new result directory for each run")
    attempts = []
    log = {
        "model_sha256": hashlib.sha256(raw).hexdigest(),
        "strategy": a.strategy,
        "initial_incumbent": horizon,
        "budget": a.deterministic_time,
        "attempts": attempts,
        "seed": a.seed,
        "workers": 1,
        "span": a.span,
        "fold_calendar": a.fold_calendar,
        "slice_time": a.slice_time,
        "full_fraction": a.full_fraction,
        "target": a.target,
        "seam_override": a.seam,
    }

    def record(row, witness):
        attempts.append(row)
        log["deterministic_time"] = row["cumulative_deterministic_time"]
        log["incumbent"] = row["incumbent"]
        if witness is not None:
            write(a.out / "solution.json", witness)
        write(a.out / "report.json", log)
        print(json.dumps(row), flush=True)

    log["exported_floor"] = makespan_floor(proto, goal)
    write(a.out / "report.json", log)
    improve(proto, ind, incumbent, a, record)


if __name__ == "__main__":
    main()
